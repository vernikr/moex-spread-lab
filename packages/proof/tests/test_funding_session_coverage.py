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
        return SimpleNamespace(rows=[{"begin": d + " 10:00:00", "volume": 0} for d in days])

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
    assert {secid for secid, _ in requested} == {pair["near"], pair["far"]}
    assert all(columns == ("begin",) for _, columns in requested)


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


@pytest.mark.parametrize("missing", ["outside", "inside", "far_settlement", "far_row"])
def test_pair_coverage_bounds_exclude_only_outside_lifetime_not_interior_gaps(tmp_path, missing):
    pair = next(p for p in PAIRS if p["family"] == "perpetual_quarterly_same_asset")
    days = ["2026-01-12", "2026-01-13", "2026-01-14", "2026-01-15", "2026-01-16"]
    rows = {
        pair["near"]: [
            {
                "TRADEDATE": d,
                "SWAPRATE": None if d in (days[0], days[-1]) else 0.1,
                "SETTLEPRICE": 10,
                "VOLUME": 0,
            }
            for d in days
        ],
        pair["far"]: [{"TRADEDATE": d, "SETTLEPRICE": 10, "VOLUME": 0} for d in days[1:-1]],
    }
    if missing == "inside":
        rows[pair["near"]][2]["SWAPRATE"] = None
        # An unbounded gap cannot be replaced by the existing midpoint policy.
        rows[pair["near"]][1]["SWAPRATE"] = None
    elif missing == "far_settlement":
        rows[pair["far"]][1]["SETTLEPRICE"] = None
    elif missing == "far_row":
        rows[pair["far"]].pop(1)
    inputs = SimpleNamespace(
        root=tmp_path,
        history_cache=lambda pid: tmp_path,
        bars=lambda pid, secid, **kw: SimpleNamespace(
            rows=[
                {"begin": d + " 10:00:00", "volume": 0}
                for d in (days if secid == pair["near"] else days[1:-1])
            ]
        ),
    )
    files = [tmp_path / "price.json", tmp_path / "funding.json"]
    for path in files:
        path.write_text("{}")
    funding = ProofFunding(inputs, history_fn=lambda inp, pid, secid: {"rows": rows[secid]})
    assert funding.coverage_days(pair, "mean_reversion") == set(days[1:-1])
    assert funding.coverage_days(pair, "funding_only") == set(days[1:-1])
    available, _ = funding.statuses(pair, files[:1], files[1:])
    assert available["mean_reversion"] is (missing != "inside")
    assert available["funding_only"] is (missing == "outside")
    if missing == "outside":
        assert set(funding.carry_window(pair, 0).resolve().rates) == set(days[1:-1])
    else:
        with pytest.raises(W0Error):
            funding.carry_window(pair, 0).resolve()


def test_candle_and_settlement_strategies_use_their_own_coverage(funding_inputs):
    pair, days, inputs, _, files = funding_inputs
    # The candle proof starts later; older unresolved funding must only block carry.
    inputs.bars = lambda pid, secid, **kw: SimpleNamespace(rows=[{"begin": days[-1] + " 10:00:00"}])
    funding = ProofFunding(
        inputs,
        history_fn=lambda inp, pid, secid: {
            "rows": [
                {"TRADEDATE": d, "SETTLEPRICE": 10, "SWAPRATE": None if d == days[0] else 0}
                for d in days
            ]
        },
    )
    available, reasons = funding.statuses(pair, files[:1], files[1:])
    assert available == {"mean_reversion": True, "funding_only": False}
    assert set(reasons) == {"funding_only"}


def test_settlement_gap_after_prefix_does_not_block_prefix_or_disappear_in_full(funding_inputs):
    pair, days, inputs, _, files = funding_inputs

    def history(inp, pid, secid):
        return {
            "rows": [
                {
                    "TRADEDATE": d,
                    "SWAPRATE": 0.1,
                    "SETTLEPRICE": None if secid == pair["far"] and d == days[-1] else 10,
                }
                for d in days
            ]
        }

    funding = ProofFunding(inputs, history_fn=history)
    available, _ = funding.statuses(pair, files[:1], files[1:], through=days[0])
    assert all(available.values())
    window = funding.carry_window(pair, 0)
    assert set(window.resolve(days[0]).rates) == {days[0]}
    with pytest.raises(W0Error, match="расчётной цены"):
        window.resolve()
