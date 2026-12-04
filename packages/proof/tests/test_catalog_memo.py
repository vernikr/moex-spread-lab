"""In-memory catalog memo and single summary pass per pair leg (#480)."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from moex_spread_lab.core.settings import ResearchSettings
from moex_spread_lab.proof import catalog_store
from moex_spread_lab.proof.service import ProofService
from moex_spread_lab.strategies.pair_screener import catalog as pair_catalog
from moex_spread_lab.strategies.pair_screener.inputs import CandleSummary, ScreenerInputs
from test_windows_catalog_store import _setup_published_workspace


def test_unchanged_artifact_is_served_without_reading_or_parsing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_published_workspace(tmp_path)
    svc = ProofService(tmp_path)
    try:
        settings = ResearchSettings(timeframe="1d")
        first = svc.catalog(settings)
        second = svc.catalog(ResearchSettings(timeframe="1h"))
        parses: list[int] = []
        original = catalog_store._parse_base_bytes

        def counting(raw: bytes) -> dict[str, Any] | None:
            parses.append(len(raw))
            return original(raw)

        monkeypatch.setattr(catalog_store, "_parse_base_bytes", counting)
        assert svc.catalog(settings) == first
        assert svc.catalog(ResearchSettings(timeframe="1h")) == second
        assert parses == []

        # A replaced artifact is noticed through its stat identity and re-validated.
        path = tmp_path / catalog_store.WINDOWS_CATALOG_REL
        artifact = json.loads(path.read_text())
        artifact["schema_version"] = "msl.windows-catalog.v5"
        path.write_text(json.dumps(artifact))
        stamp = path.stat().st_mtime_ns + 1_000_000
        os.utime(path, ns=(stamp, stamp))
        assert svc.catalog(settings) == first
        assert parses
        assert (
            json.loads(path.read_text())["schema_version"] == catalog_store.WINDOWS_CATALOG_SCHEMA
        )
    finally:
        svc.close()


def test_projected_payload_is_a_defensive_copy(tmp_path: Path) -> None:
    _setup_published_workspace(tmp_path)
    svc = ProofService(tmp_path)
    try:
        settings = ResearchSettings(timeframe="1d", initial_capital_rub=300_000.0)
        first = svc.catalog(settings)
        snapshot = json.dumps(first, sort_keys=True)
        first["pair_screen"]["pairs"].clear()
        first["assets"].clear()
        first["initial_capital_rub"] = 1.0
        again = svc.catalog(settings)
        assert json.dumps(again, sort_keys=True) == snapshot
        other = svc.catalog(ResearchSettings(timeframe="1d", initial_capital_rub=10_000.0))
        assert other["initial_capital_rub"] == 10_000.0
        assert other["pair_screen"] == again["pair_screen"]
    finally:
        svc.close()


@pytest.mark.parametrize("timeframe", ["1d", "1h"])
def test_catalog_reads_each_leg_summary_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, timeframe: str
) -> None:
    _setup_published_workspace(tmp_path)
    svc = ProofService(tmp_path)
    try:
        calls: list[tuple[str, str, str]] = []
        original = ScreenerInputs.summary

        def counting(
            self: ScreenerInputs,
            pair_id: str,
            secid: str,
            timeframe: str = "1d",
            *,
            through: str | None = None,
        ) -> CandleSummary:
            calls.append((pair_id, secid, timeframe))
            return original(self, pair_id, secid, timeframe, through=through)

        monkeypatch.setattr(ScreenerInputs, "summary", counting)
        result = pair_catalog(svc.screener_inputs, timeframe=timeframe)
        assert calls
        # Sub-daily diagnostics may consult the daily series once as a fallback.
        assert len(calls) == len(set(calls))
        assert {pid for pid, _, _ in calls} <= {entry["id"] for entry in result["pairs"]}
    finally:
        svc.close()
