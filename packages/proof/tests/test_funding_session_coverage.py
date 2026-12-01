"""Funding evidence follows perpetual sessions, never either leg's turnover."""

from types import SimpleNamespace

import pytest

from moex_spread_lab.core.w0 import W0Error
from moex_spread_lab.strategies.funding_carry.proof_funding import (
    HISTORY_WINDOWS,
    PAIRS,
    ProofFunding,
)


@pytest.fixture
def funding_inputs(tmp_path):
    pair = next(p for p in PAIRS if p["family"] == "perpetual_quarterly_same_asset")
    start, end = HISTORY_WINDOWS[pair["pair_id"]]
    days = [start, end]
    requested = []

    def bars(pid, secid, *, columns):
        requested.append((secid, columns))
        return SimpleNamespace(rows=[{"begin": start + " 10:00:00", "volume": 0}])

    inputs = SimpleNamespace(root=tmp_path, bars=bars, history_cache=lambda pid: tmp_path)
    files = [tmp_path / "prices.json", tmp_path / "funding.json"]
    for path in files:
        path.write_text("{}")
    return pair, days, inputs, requested, files


@pytest.mark.parametrize("volume", [0, 1, 10000, None])
def test_zero_turnover_does_not_remove_funding_sessions(funding_inputs, volume):
    pair, days, inputs, requested, files = funding_inputs

    def history(inp, pid, secid):
        return {
            "rows": [
                {"TRADEDATE": d, "SWAPRATE": 0.1, "SETTLEPRICE": 10, "VOLUME": volume} for d in days
            ]
        }

    funding = ProofFunding(inputs, history_fn=history)
    assert funding.session_days(pair) == set(days)
    assert funding.statuses(pair, files[:1], files[1:]) == (
        {"mean_reversion": True, "funding_only": True},
        {},
    )
    assert set(funding.carry_window(pair, 0).resolve().rates) == set(days)
    assert len(requested) == 1
    assert all(secid == pair["near"] and columns == ("begin",) for secid, columns in requested)


def test_missing_funding_on_untraded_session_is_not_skipped(funding_inputs):
    pair, days, inputs, _, files = funding_inputs

    def history(inp, pid, secid):
        return {
            "rows": [
                {"TRADEDATE": d, "SWAPRATE": 0.1 if d == days[0] else None, "SETTLEPRICE": 10}
                for d in days
            ]
        }

    funding = ProofFunding(inputs, history_fn=history)
    available, reasons = funding.statuses(pair, files[:1], files[1:])
    assert not any(available.values())
    assert reasons
    with pytest.raises(W0Error):
        funding.carry_window(pair, 0).resolve()


def test_missing_far_settlement_is_not_hidden_by_zero_volume(funding_inputs):
    pair, days, inputs, _, files = funding_inputs

    def history(inp, pid, secid):
        return {
            "rows": [
                {
                    "TRADEDATE": d,
                    "SWAPRATE": 0.1,
                    "SETTLEPRICE": None if secid == pair["far"] else 10,
                }
                for d in days
            ]
        }

    funding = ProofFunding(inputs, history_fn=history)
    available, reasons = funding.statuses(pair, files[:1], files[1:])
    assert not available["funding_only"]
    assert "funding_only" in reasons
