"""Calendar liquid sub-period through the proof service: [L, R] accounting (issue #669).

The calendar liquidity series is the spread's own native volume against the catalog margin.
Daily rows store that volume under ``min_volume`` (study.py); there is no leg-volume fallback.
"""

from __future__ import annotations

import json

import pytest

from moex_spread_lab.core.liquidity import LiquidityUnavailableError
from moex_spread_lab.core.settings import save_settings
from moex_spread_lab.proof.proof_search import research_run
from moex_spread_lab.proof.service import ProofService
from workspace_fixtures import build_calendar_root

REQUEST = {
    "universe": "calendar_native",
    "asset": "SR",
    "pair": "SRH3/SRM3",
    "strategy": "zscore_mean_reversion",
    "fill": "next_open",
    "parameters": {"entry_z": 1.5, "exit_z": 0.5, "window": 20},
}


def _run(root, liquidity_period: str) -> dict:
    save_settings(root, {"random_seed": 41, "liquidity_period": liquidity_period})
    service = ProofService(root)
    try:
        return research_run(service, dict(REQUEST), optimize=False)
    finally:
        service.close()


def _set_spread_volume(root, liquid_volume: float, thin_volume: float) -> None:
    """Shape the native spread VOLUME: a liquid middle block, thin (non-zero) edges."""
    for path in (root / "data/spread-history-cache").glob("SRH3SRM3-*-0.json"):
        payload = json.loads(path.read_text(encoding="utf-8"))
        block = payload["payload"]["history"]
        date_index = block["columns"].index("TRADEDATE")
        volume_index = block["columns"].index("VOLUME")
        dates = sorted({str(row[date_index])[:10] for row in block["data"]})
        middle = set(dates[15:52])
        for row in block["data"]:
            in_middle = str(row[date_index])[:10] in middle
            row[volume_index] = liquid_volume if in_middle else thin_volume
        path.write_text(json.dumps(payload), encoding="utf-8")


def test_zero_native_spread_volume_is_unavailable_not_full_history(tmp_path) -> None:
    build_calendar_root(tmp_path)
    _set_spread_volume(tmp_path, 0.0, 0.0)
    with pytest.raises(LiquidityUnavailableError, match="liquid sub-period"):
        _run(tmp_path, "kadane_discrete")


def test_calendar_liquid_run_accounts_only_inside_the_liquid_period(tmp_path) -> None:
    build_calendar_root(tmp_path)
    full = _run(tmp_path, "full")
    _set_spread_volume(tmp_path, 5000.0, 1.0)
    liquid = _run(tmp_path, "kadane_discrete")

    period = liquid["provenance"]["liquid_window"]
    first, last = period["first_session"], period["last_session"]
    assert period["period"] == "kadane_discrete"
    assert first <= last
    # The liquid run accounts for a strict sub-period of the full history, not all of it.
    assert len(liquid["series"]) < len(full["series"])
    account_days = [str(row["date"])[:10] for row in liquid["series"]]
    assert min(account_days) >= first
    assert max(account_days) <= last
    assert liquid["trades"], "the liquid sub-period must still produce trades"
    for trade in liquid["trades"]:
        assert first <= str(trade["entry"]["date"])[:10] <= last
