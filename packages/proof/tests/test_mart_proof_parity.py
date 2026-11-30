"""Numerical, run_id, and zero-legacy-read parity across 1d and 1h mart readers (#398)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from moex_spread_lab.core.settings import ResearchSettings, save_settings
from moex_spread_lab.core.w0 import canonical_bytes, sha256_bytes
from moex_spread_lab.data.iss import history_eligibility
from moex_spread_lab.data.lake.inputs_manifest import build_inputs_manifest
from moex_spread_lab.data.lake.io import atomic_write_json
from moex_spread_lab.data.lake.refresh_publication import GENERATION_MANIFEST, publish_mart
from moex_spread_lab.proof.service import ProofService
from perf_equivalence_fixtures import (
    _build_h1_workspace,
    calendar_spread_request,
    pair_screen_request,
)

TEST_PAIRS = (
    {
        "pair_id": "CNYRUBF/CRZ6",
        "near": "CNYRUBF",
        "far": "CRZ6",
        "family": "perpetual_quarterly_same_asset",
    },
)


def _ensure_hex64(mapping: dict[str, Any], key: str) -> None:
    val = mapping.get(key)
    if isinstance(val, str) and val and len(val) != 64:
        mapping[key] = sha256_bytes(val.encode("utf-8"))


def _normalize_candle_file(candle_file: Path) -> None:
    doc = json.loads(candle_file.read_text(encoding="utf-8"))
    for row in doc.get("rows", []):
        row.setdefault("end", row["begin"])
        src = row.get("source")
        if isinstance(src, dict):
            _ensure_hex64(src, "raw_response_sha256")
    candle_file.write_text(json.dumps(doc), encoding="utf-8")


def _normalize_for_mart_schema(root: Path) -> None:
    for folder in ("candles", "candles-screen", "candles/1h"):
        for candle_file in (root / "data/w1" / folder).glob("*_1[dh].json"):
            _normalize_candle_file(candle_file)
    for hist_dir in ("spread-history-cache", "carry-history-cache", "carry-screen-history-cache"):
        for page_file in (root / "data" / hist_dir).glob("*.json"):
            doc = json.loads(page_file.read_text(encoding="utf-8"))
            _ensure_hex64(doc, "raw_response_sha256")
            _ensure_hex64(doc, "response_sha256")
            page_file.write_text(json.dumps(doc), encoding="utf-8")
    lqdt_path = root / "data/benchmark/lqdt-lineage.json"
    lqdt = json.loads(lqdt_path.read_text(encoding="utf-8"))
    for row in lqdt.get("rows", []):
        row.setdefault("source_kind", "synthetic")
        row.setdefault("source_ticker", "LQDT")
    lqdt_path.write_text(json.dumps(lqdt), encoding="utf-8")


def _prepare_mart_eligible_workspace(root: Path) -> None:
    _build_h1_workspace(root)
    _normalize_for_mart_schema(root)
    for rel, vintage in (
        ("data/w1/current-intake.json", "current_snapshot"),
        ("data/w1/historical-contracts.json", "current_snapshot_fallback_assumed"),
    ):
        path = root / rel
        doc = json.loads(path.read_text(encoding="utf-8"))
        for row in doc.get("instruments", []):
            row.setdefault("lot_size", 100)
            row.setdefault("source_vintage", vintage)
            row.setdefault("historical_evidence", False)
        path.write_text(json.dumps(doc), encoding="utf-8")
    for name in ("spread-history-cache", "carry-history-cache", "carry-screen-history-cache"):
        (root / "data" / name).mkdir(parents=True, exist_ok=True)
    manifest = build_inputs_manifest(
        root, registry=TEST_PAIRS, timeframes=("1d", "1h"), as_of="2026-02-01"
    )
    atomic_write_json(root / GENERATION_MANIFEST, manifest)


def _proof_suite(root: Path) -> dict[str, bytes]:
    results: dict[str, bytes] = {}
    cases: tuple[tuple[str, str, dict[str, Any]], ...] = (
        ("cal_1d_zscore", "1d", calendar_spread_request()),
        (
            "cal_1d_ruonia",
            "1d",
            calendar_spread_request(
                strategy="convergence_to_ruonia",
                parameters={"threshold_pp": 0.5},
            ),
        ),
        ("cal_1h_zscore", "1h", calendar_spread_request()),
        ("pair_1d_mr", "1d", pair_screen_request()),
        (
            "pair_1d_carry",
            "1d",
            {k: v for k, v in pair_screen_request(strategy="funding_only").items() if k != "fill"},
        ),
        ("pair_1h_mr", "1h", pair_screen_request()),
    )
    for name, tf, selection in cases:
        save_settings(
            root,
            {
                "timeframe": tf,
                "allow_failed_volume": True,
                "allow_failed_capital": True,
                "initial_capital_rub": 500_000.0,
            },
        )
        svc = ProofService(root)
        try:
            payload = svc.proof(selection)
            assert payload.get("run_id"), f"missing run_id for {name}"
            results[name] = canonical_bytes(payload)
        finally:
            svc.close()
    for tf in ("1d", "1h"):
        svc = ProofService(root)
        try:
            cat = svc.catalog(ResearchSettings(timeframe=tf, initial_capital_rub=500_000.0))
            cat_without_epoch = {k: v for k, v in cat.items() if k != "dataset_epoch"}
            results[f"catalog_{tf}"] = canonical_bytes(cat_without_epoch)
        finally:
            svc.close()
    return results


def _unlink_legacy_sources(root: Path) -> None:
    for folder in ("candles", "candles-screen", "candles/1h"):
        directory = root / "data/w1" / folder
        if directory.is_dir():
            for candle_file in directory.glob("*.json"):
                if candle_file.name != "summary.json":
                    candle_file.unlink()
    for hist_dir in ("spread-history-cache", "carry-history-cache", "carry-screen-history-cache"):
        for page_file in (root / "data" / hist_dir).glob("*.json"):
            page_file.unlink()
    for rel in (
        "data/w1/current-intake.json",
        "data/w1/historical-contracts.json",
        "data/benchmark/lqdt-lineage.json",
        "data/benchmark-cache/CBR_RUONIA.json",
    ):
        (root / rel).unlink(missing_ok=True)


def test_mart_readers_preserve_exact_parity_without_legacy_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MOEX_DERIVED_CACHE", "0")
    _prepare_mart_eligible_workspace(tmp_path)
    legacy = _proof_suite(tmp_path)

    publish_mart(tmp_path)

    elig_calls: list[Any] = []
    orig_sig = history_eligibility.history_eligibility_signature
    monkeypatch.setattr(
        history_eligibility,
        "history_eligibility_signature",
        lambda dirs: elig_calls.append(dirs) or orig_sig(dirs),
    )

    with_mart = _proof_suite(tmp_path)
    assert elig_calls == []
    for key, expected_raw in legacy.items():
        assert with_mart[key] == expected_raw, f"mart parity mismatch for {key}"

    _unlink_legacy_sources(tmp_path)
    without_legacy = _proof_suite(tmp_path)
    for key, expected_raw in legacy.items():
        assert without_legacy[key] == expected_raw, f"mart-only parity mismatch for {key}"
