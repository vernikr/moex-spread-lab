"""Tests for capital-invariant windows-catalog materialization and <5 ms projection (#398)."""

from __future__ import annotations

import json
import os
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from moex_spread_lab.core import code_digest
from moex_spread_lab.core.settings import ResearchSettings
from moex_spread_lab.core.w0 import canonical_bytes
from moex_spread_lab.data.iss import history_eligibility
from moex_spread_lab.data.lake.inputs_manifest import build_inputs_manifest
from moex_spread_lab.data.lake.io import atomic_write_json
from moex_spread_lab.data.lake.mart_reader import MartReader
from moex_spread_lab.data.lake.refresh_publication import GENERATION_MANIFEST, publish_mart
from moex_spread_lab.proof import catalog_store, payload_tools
from moex_spread_lab.proof.service import ProofService
from perf_equivalence_fixtures import installed_plugin
from test_mart_proof_parity import (
    TEST_PAIRS,
    _prepare_mart_eligible_workspace,
    _unlink_legacy_sources,
)


def _setup_published_workspace(root: Path) -> str:
    _prepare_mart_eligible_workspace(root)
    publish_mart(root)
    return MartReader(root).digest


def _assert_warm_projection_memo_hits(svc: ProofService, monkeypatch: pytest.MonkeyPatch) -> None:
    warm_settings = ResearchSettings(timeframe="1h", initial_capital_rub=250_000.0)
    serializations: list[int] = []
    orig_canonical = catalog_store.canonical_bytes

    def counting_canonical(value: Any) -> bytes:
        raw = orig_canonical(value)
        serializations.append(len(raw))
        return raw

    monkeypatch.setattr(catalog_store, "canonical_bytes", counting_canonical)
    first_warm = svc.catalog(warm_settings)
    assert len(serializations) == 2  # plugin list + full payload on first projection

    serializations.clear()
    for _ in range(8):
        again = svc.catalog(warm_settings)
        assert again == first_warm
        assert again is not first_warm
    assert len(serializations) == 8  # plugin-list key only; payload never re-serialized


def test_windows_catalog_materializes_capital_invariant_schema_and_projects_fast(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mart_sha = _setup_published_workspace(tmp_path)
    builds: list[tuple[str, float]] = []
    orig_build = payload_tools._build_catalog

    def counting_build(svc: Any, settings: ResearchSettings) -> dict[str, Any]:
        builds.append((settings.timeframe, settings.initial_capital_rub))
        return orig_build(svc, settings)

    monkeypatch.setattr(payload_tools, "_build_catalog", counting_build)

    svc = ProofService(tmp_path)
    try:
        cat_hi = svc.catalog(ResearchSettings(timeframe="1d", initial_capital_rub=500_000.0))
        assert len(builds) == 2  # 1d + 1h materialized once
        assert cat_hi["dataset_epoch"] == mart_sha

        artifact = json.loads((tmp_path / catalog_store.WINDOWS_CATALOG_REL).read_text())
        assert artifact["schema_version"] == catalog_store.WINDOWS_CATALOG_SCHEMA
        assert artifact["mart_sha256"] == mart_sha
        assert artifact["math_code_digest"] == code_digest.math_code_digest()

        cal_1h_win = artifact["timeframes"]["1h"]["calendar"]["assets"][0]["windows"][0]
        assert not {
            "max_pair_margin_rub",
            "min_liquidity_volume",
            "passes_capital_screen",
        }.intersection(cal_1h_win)

        pair_1d_entry = next(
            p
            for p in artifact["timeframes"]["1d"]["pair_screen"]["pairs"]
            if p["id"] == "CNYRUBF/CRZ6"
        )
        assert not {
            "max_pair_margin_rub",
            "passes_capital_screen",
            "current_margin_pct",
        }.intersection(pair_1d_entry)
        assert "proof_plugins" not in artifact["timeframes"]["1d"]["pair_screen"]

        # Warm projection across varying capitals & timeframes must neither rebuild
        # nor reload the validated artifact once in-memory memoization is warm.
        svc.catalog(ResearchSettings(timeframe="1d", initial_capital_rub=500_000.0))
        reloads: list[Path] = []
        monkeypatch.setattr(
            catalog_store,
            "_load_valid_base_catalog",
            lambda path, *rest: (
                reloads.append(path) or catalog_store._parse_base_bytes(path.read_bytes())
            ),
        )

        for cap in (5_000.0, 500_000.0, 0.01):
            for tf in ("1d", "1h"):
                settings = ResearchSettings(timeframe=tf, initial_capital_rub=cap)
                projected = svc.catalog(settings)
                assert len(builds) == 2 and reloads == []
                assert all(
                    not {"passes_capital_screen", "max_pair_margin_rub"}.intersection(window)
                    for asset in projected["assets"]
                    for window in asset["windows"]
                )
                if tf == "1d":
                    assert projected["assets"] == cat_hi["assets"]

                expected = orig_build(svc, settings)
                expected["dataset_epoch"] = mart_sha
                assert canonical_bytes(projected) == canonical_bytes(expected)

        _assert_warm_projection_memo_hits(svc, monkeypatch)
        assert reloads == [] and len(builds) == 2
    finally:
        svc.close()


def test_catalog_hit_performs_zero_walks_or_legacy_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mart_sha = _setup_published_workspace(tmp_path)
    first = ProofService(tmp_path)
    try:
        first.catalog(ResearchSettings(timeframe="1d", initial_capital_rub=300_000.0))
    finally:
        first.close()

    _unlink_legacy_sources(tmp_path)

    def forbidden(*_args: Any, **_kwargs: Any) -> Any:
        pytest.fail("forbidden filesystem walk or legacy eligibility scan on catalog hit")

    monkeypatch.setattr(os, "walk", forbidden)
    monkeypatch.setattr(history_eligibility, "history_eligibility_signature", forbidden)

    second = ProofService(tmp_path)
    try:
        res_1d = second.catalog(ResearchSettings(timeframe="1d", initial_capital_rub=10_000.0))
        res_1h = second.catalog(ResearchSettings(timeframe="1h", initial_capital_rub=900_000.0))
        assert res_1d["dataset_epoch"] == mart_sha
        assert res_1h["dataset_epoch"] == mart_sha
        for payload, capital in ((res_1d, 10_000.0), (res_1h, 900_000.0)):
            assert payload["initial_capital_rub"] == capital
            assert all(
                not {"passes_capital_screen", "max_pair_margin_rub"}.intersection(window)
                for asset in payload["assets"]
                for window in asset["windows"]
            )
    finally:
        second.close()


def test_dynamic_plugin_projection_without_rebuilding_artifact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_published_workspace(tmp_path)
    svc = ProofService(tmp_path)
    try:
        svc.catalog(ResearchSettings(timeframe="1d"))
        builds: list[Any] = []
        orig_mat = catalog_store._materialize_base_catalog
        monkeypatch.setattr(
            catalog_store,
            "_materialize_base_catalog",
            lambda *a, **kw: builds.append(1) or orig_mat(*a, **kw),
        )
        plugin_src = """
from moex_spread_lab.strategies.pair_mean_reversion.plugin import PairMeanReversionPlugin
class DemoDailyPairPlugin(PairMeanReversionPlugin):
    strategy_id = "demo_daily_pair_cat"
    family_id = "demo_daily_pair_cat"
    proof_adapter = "daily_pair_price_intents.v1"
    requires_daily_bars = True
PLUGIN = DemoDailyPairPlugin()
"""
        with installed_plugin(
            tmp_path,
            monkeypatch,
            "demo_cat_plugin",
            plugin_src,
            {"demo_daily_pair_cat": "PLUGIN"},
        ):
            c1d = svc.catalog(ResearchSettings(timeframe="1d"))
            c1h = svc.catalog(ResearchSettings(timeframe="1h"))
            assert builds == []
            p1d = next(
                p for p in c1d["pair_screen"]["proof_plugins"] if p["id"] == "demo_daily_pair_cat"
            )
            p1h = next(
                p for p in c1h["pair_screen"]["proof_plugins"] if p["id"] == "demo_daily_pair_cat"
            )
            assert p1d["timeframe_supported"] is True
            assert p1h["timeframe_supported"] is False
    finally:
        svc.close()


def test_honesty_invalidation_on_code_digest_and_mart_epoch_and_single_flight(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mart_sha_1 = _setup_published_workspace(tmp_path)
    mat_calls: list[tuple[str, str]] = []
    orig_mat = catalog_store._materialize_base_catalog

    def slow_counting_mat(
        service: Any, mart_sha: str, digest: str, ruonia_digest: str | None, build_fn: Any
    ) -> dict[str, Any]:
        mat_calls.append((mart_sha, digest))
        time.sleep(0.03)
        return orig_mat(service, mart_sha, digest, ruonia_digest, build_fn)

    monkeypatch.setattr(catalog_store, "_materialize_base_catalog", slow_counting_mat)

    svc = ProofService(tmp_path)
    try:
        # 1. Single-flight: 6 concurrent cold requests must materialize only once.
        with ThreadPoolExecutor(max_workers=6) as pool:
            futures = [
                pool.submit(
                    svc.catalog,
                    ResearchSettings(timeframe="1d", initial_capital_rub=100_000.0 * (i + 1)),
                )
                for i in range(6)
            ]
            results = [f.result() for f in futures]
        assert len(mat_calls) == 1
        assert all(r["dataset_epoch"] == mart_sha_1 for r in results)

        # 2. math_code_digest change triggers immediate rebuild (never stale).
        fake_digest = "f" * 64
        monkeypatch.setattr(code_digest, "math_code_digest", lambda root=None: fake_digest)
        rebuilt = svc.catalog(ResearchSettings(timeframe="1d"))
        assert len(mat_calls) == 2
        assert mat_calls[-1] == (mart_sha_1, fake_digest)
        persisted = json.loads(
            (tmp_path / catalog_store.WINDOWS_CATALOG_REL).read_text(encoding="utf-8")
        )
        assert persisted["math_code_digest"] == fake_digest
        assert rebuilt["dataset_epoch"] == mart_sha_1

        # 3. mart_sha256 change triggers immediate rebuild and updates dataset_epoch.
        crz6_path = tmp_path / "data/w1/candles-screen/CRZ6_1h.json"
        doc = json.loads(crz6_path.read_text(encoding="utf-8"))
        doc["rows"][0]["volume"] = int(doc["rows"][0]["volume"]) + 7
        crz6_path.write_text(json.dumps(doc), encoding="utf-8")
        manifest = build_inputs_manifest(
            tmp_path, registry=TEST_PAIRS, timeframes=("1d", "1h"), as_of="2026-02-01"
        )
        atomic_write_json(tmp_path / GENERATION_MANIFEST, manifest)
        publish_mart(tmp_path)
        mart_sha_2 = MartReader(tmp_path).digest
        assert mart_sha_2 != mart_sha_1

        after_pub = svc.catalog(ResearchSettings(timeframe="1h"))
        assert len(mat_calls) == 3
        assert after_pub["dataset_epoch"] == mart_sha_2
    finally:
        svc.close()


def test_cold_checkout_without_mart_or_inputs_fails_closed_offline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MOEX_OFFLINE_ONLY", "1")
    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda *_a, **_kw: pytest.fail("unexpected network I/O on cold checkout"),
    )
    svc = ProofService(tmp_path)
    try:
        cat = svc.catalog(ResearchSettings(timeframe="1d"))
        assert "min_daily_volume" not in cat
        assert cat["assets"] == []
        assert "error" in cat
        assert "dataset_epoch" not in cat
        assert all(p["status"] == "intake_required" for p in cat["pair_screen"]["pairs"])
    finally:
        svc.close()


def test_previous_screening_schema_is_not_reused(tmp_path: Path) -> None:
    _setup_published_workspace(tmp_path)
    svc = ProofService(tmp_path)
    try:
        svc.catalog(ResearchSettings(timeframe="1d"))
        path = tmp_path / catalog_store.WINDOWS_CATALOG_REL
        artifact = json.loads(path.read_text())
        artifact["schema_version"] = "msl.windows-catalog.v5"
        for parts in artifact["timeframes"].values():
            parts["calendar"]["min_daily_volume"] = 100
        for asset in artifact["timeframes"]["1h"]["calendar"]["assets"]:
            for window in asset["windows"]:
                window.update(tradable_every_session=False, min_liquidity_volume=-1)
        path.write_text(json.dumps(artifact))
        result = svc.catalog(ResearchSettings(timeframe="1h"))
        assert json.loads(path.read_text())["schema_version"] == "msl.windows-catalog.v7"
        assert "min_daily_volume" not in result
        for asset in result["assets"]:
            for window in asset["windows"]:
                assert not {
                    "tradable_every_session",
                    "tradable_every_day",
                    "min_liquidity_volume",
                    "min_spread_volume",
                    "max_pair_margin_rub",
                    "passes_capital_screen",
                }.intersection(window)
    finally:
        svc.close()
