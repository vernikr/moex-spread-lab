"""Single-window asynchronous plateau is identical to the original full report."""

from pathlib import Path

import pytest

from moex_spread_lab.core.settings import ResearchSettings
from moex_spread_lab.core.w0 import W0Error, canonical_bytes
from moex_spread_lab.proof.proof_search import research_run, single_plateau
from moex_spread_lab.proof.service import ProofService
from perf_equivalence_fixtures import (
    _build_h1_workspace,
    calendar_spread_request,
    pair_screen_request,
)


@pytest.mark.parametrize("selection", [calendar_spread_request(), pair_screen_request()])
def test_single_plateau_matches_full_report(tmp_path: Path, selection: dict) -> None:
    _build_h1_workspace(tmp_path)
    service = ProofService(tmp_path)
    try:
        settings = ResearchSettings(initial_capital_rub=500_000.0)
        full = research_run(service, selection, optimize=False, settings_override=settings)
        events: list[dict] = []
        result = single_plateau(
            service, selection, settings_override=settings, on_progress=events.append
        )
        assert canonical_bytes(result["plateau"]) == canonical_bytes(full["plateau"])
        assert result["scope"] == "single"
        assert result["initial_capital_rub"] == 500_000.0
        assert events
    finally:
        service.close()


def test_single_plateau_rejects_group_and_honors_cancellation(tmp_path: Path) -> None:
    service = ProofService(tmp_path)
    try:
        with pytest.raises(W0Error, match="одному открытому окну"):
            single_plateau(service, {**calendar_spread_request(), "targets": []})
        with pytest.raises(ConnectionAbortedError):
            single_plateau(
                service,
                calendar_spread_request(),
                check_cancelled=lambda: (_ for _ in ()).throw(ConnectionAbortedError()),
            )
    finally:
        service.close()
