"""Reversible negative free-cash gating and C99 fill-wealth parity (volume-capped.v1)."""

from __future__ import annotations

from array import array
from copy import deepcopy
from datetime import date, timedelta
from typing import Any
from unittest.mock import patch

import pytest

from moex_spread_lab.accounting.costs import lqdt_overlay_values
from moex_spread_lab.accounting.position_sizing import SIZING_POLICY, maximum_quantity, size_proof
from moex_spread_lab.accounting.sizing_fast import Terms, size_proof_fast_c
from moex_spread_lab.core import _fastcore_loader as loader
from moex_spread_lab.core.constants import MAX_OPEN_TRADES
from moex_spread_lab.core.settings import ResearchSettings


def _make_unit(
    near: tuple[float, ...],
    entries: tuple[tuple[int, int], ...],
    *,
    margin: float = 5000.0,
    marks: tuple[float, ...] | None = None,
    fill: str = "next_open",
) -> tuple[dict, dict[str, float], dict[str, dict]]:
    days = [(date(2026, 1, 1) + timedelta(days=i)).isoformat() for i in range(len(near))]
    rows = [
        {
            "date": day,
            "near": px,
            "far": 50000.0,
            "spread": px - 50000.0,
            "near_open": px,
            "far_open": 50000.0,
            "volume_eligible": True,
            "spread_volume": 1_000_000,
            "near_volume": 1_000_000,
            "far_volume": 1_000_000,
            "funding_rub": None,
            "funding_contracts": 0,
        }
        for day, px in zip(days, near, strict=True)
    ]

    def _fill(idx: int) -> dict:
        return {
            "date": days[idx],
            "near_price": near[idx],
            "far_price": 50000.0,
            "spread_fill": near[idx] - 50000.0,
            "costs": {},
        }

    trades = [
        {
            "number": num,
            "quantity": 1,
            "side": "long_spread",
            "entry": _fill(a),
            "exit": _fill(b),
            "margin_rub": margin,
            "open_at_end": False,
            "signal": {"kind": "synthetic", "date": days[a]},
        }
        for num, (a, b) in enumerate(entries, 1)
    ]
    unit = {
        "run_id": "unit-v4",
        "universe": "pair_screen",
        "selection": {
            "universe": "pair_screen",
            "strategy": "mean_reversion",
            "parameters": {},
            "fill": fill,
        },
        "instrument": {"near": "SRZ6", "far": "GZZ6"},
        "contract": {},
        "window": {},
        "series": rows,
        "trades": trades,
        "summary": {},
        "notes": [],
    }
    contracts = {
        secid: {
            "secid": secid,
            "tick_size": 1.0,
            "tick_value": margin / 5000.0,
            "initial_margin": None,
            "tariff_group": "stock",
        }
        for secid in ("SRZ6", "GZZ6")
    }
    day_marks = dict(zip(days, marks, strict=True)) if marks else dict.fromkeys(days, 1.0)
    return unit, day_marks, contracts


def _assert_three_way_parity(
    unit: dict, marks: dict[str, float], contracts: dict, settings: ResearchSettings | None = None
) -> dict:
    settings = settings or ResearchSettings()
    full = size_proof(deepcopy(unit), marks, settings, contracts, metrics_only=False)
    c_metrics = size_proof(deepcopy(unit), marks, settings, contracts, metrics_only=True)
    with patch("moex_spread_lab.accounting.position_sizing.load_fastcore", return_value=None):
        py_metrics = size_proof(deepcopy(unit), marks, settings, contracts, metrics_only=True)

    assert full["sizing"]["policy"] == SIZING_POLICY == "max-affordable-volume-capped.v1"
    assert full["summary"]["ledger_reconciliation_rub"] == 0.0
    assert [t["quantity"] for t in full["trades"]] == [t["quantity"] for t in c_metrics["trades"]]
    assert [t["quantity"] for t in full["trades"]] == [t["quantity"] for t in py_metrics["trades"]]
    assert [t["net_rub"] for t in full["trades"]] == [t["net_rub"] for t in c_metrics["trades"]]
    for t_full, t_c, t_py in zip(
        full["trades"], c_metrics["trades"], py_metrics["trades"], strict=True
    ):
        for key in (
            "gross_rub",
            "costs_rub",
            "net_rub",
            "lqdt_on_margin_rub",
            "closed_quantity",
            "remaining_quantity",
            "exit_liquidity_delay_bars",
            "exit_fills",
            "exit",
            "open_at_end",
        ):
            assert t_full.get(key) == t_c.get(key) == t_py.get(key), key
    for r_full, r_c, r_py in zip(
        full["ledger"], c_metrics["ledger"], py_metrics["ledger"], strict=True
    ):
        for key in (
            "date",
            "cumulative_net_rub",
            "account_value_rub",
            "posted_margin_rub",
            "free_cash_rub",
            "cash_shortfall",
        ):
            assert r_full[key] == r_c[key] == r_py[key]
        assert r_full["free_cash_rub"] == pytest.approx(
            r_full["account_value_rub"] - r_full["posted_margin_rub"]
        )
    return full


def test_underwater_mid_trade_dip_holds_closes_and_resumes_sizing_on_recovery() -> None:
    # Bar 0 opens 5 spreads; bar 1 drops -3000 pts/spread (-15k RUB) so free_cash < 0;
    # bar 2 rallies to +500 pts/spread and closes; bar 2 same-bar and bar 3 re-entry work.
    for entries in (((0, 2), (3, 4)), ((0, 2), (2, 4))):
        unit, marks, contracts = _make_unit(
            near=(50000.0, 47000.0, 50500.0, 50500.0, 50600.0),
            entries=entries,
        )
        proof = _assert_three_way_parity(unit, marks, contracts)
        assert proof["ledger"][1]["free_cash_rub"] < -9000.0
        assert proof["ledger"][1]["cash_shortfall"] is True
        assert [t["quantity"] for t in proof["trades"]] == [5, 5]
        assert proof["skipped_entries"] == []


def test_negative_free_cash_blocks_entries_reversibly_and_resumes_once_affordable() -> None:
    # Trade 1 loses -32k on 5 spreads -> flat account_value = free_cash < -2k on bar 1.
    # Signal on bar 2 is blocked with negative-free-cash diagnostic (no negative LQDT compounding).
    unit, marks, contracts = _make_unit(
        near=(50000.0, 43600.0, 43600.0, 43700.0),
        entries=((0, 1), (2, 3)),
    )
    days = [r["date"] for r in unit["series"]]
    marks = {days[0]: 1.0, days[1]: 1.0, days[2]: 1.2, days[3]: 1.5}
    proof = _assert_three_way_parity(unit, marks, contracts)
    assert [t["quantity"] for t in proof["trades"]] == [5]
    assert proof["ledger"][1]["free_cash_rub"] < -2000.0
    # Negative free cash never compounds at LQDT rate while flat.
    assert proof["ledger"][2]["free_cash_rub"] == pytest.approx(proof["ledger"][1]["free_cash_rub"])
    assert len(proof["skipped_entries"]) == 1
    assert "Свободный капитал отрицателен" in proof["skipped_entries"][0]["reason"]

    # Now lose -27.5k on bar 1: bar 2 has +2.29k positive free cash (< 1 spread -> skipped),
    # then LQDT triples on bar 3 (marks2[days2[3]] = 3.0 -> ~6.86k free cash); every fill
    # uses the day's LQDT close mark (#468), so bar 3 sees ~6.86k > 5k and opens 1 spread!
    unit2, _, contracts2 = _make_unit(
        near=(50000.0, 44500.0, 44500.0, 44500.0, 44600.0),
        entries=((0, 1), (2, 3), (3, 4)),
    )
    days2 = [r["date"] for r in unit2["series"]]
    marks2 = {days2[0]: 1.0, days2[1]: 1.0, days2[2]: 1.0, days2[3]: 3.0, days2[4]: 3.0}
    proof2 = _assert_three_way_parity(unit2, marks2, contracts2)
    assert 0.0 < proof2["ledger"][1]["free_cash_rub"] < 5000.0
    assert len(proof2["skipped_entries"]) == 1
    assert "Недостаточно средств на один спред" in proof2["skipped_entries"][0]["reason"]
    assert [t["quantity"] for t in proof2["trades"]] == [5, 1]


def test_multiple_dip_and_recovery_cycles_match_python_c99_and_scalar_window() -> None:
    unit, marks, contracts = _make_unit(
        near=(50000.0, 47000.0, 50400.0, 47200.0, 50800.0, 50900.0),
        entries=((0, 2), (2, 4), (4, 5)),
    )
    full = _assert_three_way_parity(unit, marks, contracts)
    assert full["ledger"][1]["cash_shortfall"] is True
    assert full["ledger"][2]["cash_shortfall"] is False
    assert full["ledger"][3]["cash_shortfall"] is True
    assert full["ledger"][4]["cash_shortfall"] is False
    assert [t["quantity"] for t in full["trades"]] == [5, 5, 5]

    fastcore = loader.load_fastcore()
    assert fastcore is not None
    settings = ResearchSettings()
    scalar_proof = deepcopy(unit)
    terms = Terms(scalar_proof, contracts, settings)
    ok = size_proof_fast_c(
        fastcore,
        scalar_proof,
        terms,
        marks,
        settings.initial_capital_rub,
        scalar_summary=(unit["series"][0]["date"], unit["series"][-1]["date"]),
    )
    assert ok is True
    summary = scalar_proof["_scalar_train_summary"]
    assert summary[3] == pytest.approx(full["ledger"][-1]["account_value_rub"])
    assert summary[4] == pytest.approx(full["ledger"][-1]["cumulative_net_rub"])
    assert summary[6] is True


def test_c99_terminal_close_mark_cannot_finance_an_earlier_entry() -> None:
    fastcore = loader.load_fastcore()
    assert fastcore is not None
    dates = [f"2026-01-0{i + 1}" for i in range(4)]
    rows = [{"funding_rub": None, "funding_contracts": 0} for _ in dates]
    specs = [
        (0, 0, 1, 1, True, 0.0, 6000.0, 5000.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0),
        (1, 1, 3, 1, False, 0.0, 100.0, 34000.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0),
    ]
    _ledger, accepted = fastcore.size_proof_metrics(
        dates,
        array("d", [1.0] * 4),
        array("d", [0.0, 6000.0, 0.0, 100.0]),
        array("d", [1.0] * 4),
        array("d", [5000.0, 34000.0, 34000.0, 34000.0]),
        array("B", [1] * 4),
        array("B", [1] * 4),
        array("B", [1] * 4),
        array("i", [1_000_000] * 4),
        rows,
        specs,
        35000.0,
        True,
        False,
        0,
        3,
    )
    # The +6000 terminal close mark happens after entries on bar 1 and cannot
    # make the RUB 34k candidate affordable at that bar's earlier fill.
    assert len(accepted) == 1


def test_lqdt_overlay_exposes_per_step_free_values() -> None:
    overlay = lqdt_overlay_values(100.0, [0.0, -150.0, -90.0], [0.0, 40.0, 0.0], [1.0, 1.1, 1.21])
    assert overlay.free_values == pytest.approx((100.0, -80.0, 20.0))
    assert list(overlay.values) == pytest.approx([100.0, -40.0, 20.0])


def test_concurrent_entry_dates_are_sized_against_one_shared_budget() -> None:
    """Two signals on one date now coexist: each entry sizes against the wealth
    remaining after the trades already opened on that bar (volume-capped spread
    entry, sub-issue #508). No silent overwrite; no single-position rejection."""
    unit, marks, contracts = _make_unit(
        (100.0, 101.0, 102.0, 103.0, 104.0, 105.0, 106.0),
        ((0, 2), (0, 3)),
    )
    # A tiny reference volume makes the entry volume cap bind at 1 spread, so the
    # first same-day trade does not consume the whole account and the second can
    # still open against the wealth left over.
    for row in unit["series"]:
        row.update(spread_volume=20.0, near_volume=20.0, far_volume=20.0)
    settings = ResearchSettings()
    # The two same-day entries must both be accepted (not fail-closed).
    full = size_proof(deepcopy(unit), marks, settings, contracts, metrics_only=False)
    assert len(full["trades"]) == 2
    # The second same-day trade sizes against the wealth left after the first.
    assert (
        full["trades"][1]["sizing"]["available_capital_rub"]
        <= (full["trades"][0]["sizing"]["available_capital_rub"])
    )
    # Metrics-only and the Python fallback agree with the full replay.
    c_metrics = size_proof(deepcopy(unit), marks, settings, contracts, metrics_only=True)
    with patch("moex_spread_lab.accounting.position_sizing.load_fastcore", return_value=None):
        py_metrics = size_proof(deepcopy(unit), marks, settings, contracts, metrics_only=True)
    assert len(c_metrics["trades"]) == len(py_metrics["trades"]) == 2


def test_prior_bar_margin_and_exit_cost_reserve_cannot_be_reused() -> None:
    unit, marks, contracts = _make_unit(
        near=(50000.0,) * 6,
        entries=((0, 3), (1, 4), (2, 5)),
        margin=5000.0,
    )
    for row in unit["series"]:
        row.update(spread_volume=40.0, near_volume=40.0, far_volume=40.0)
    settings = ResearchSettings(initial_capital_rub=12000.0, entry_volume_cap_percent=5.0)
    proof = _assert_three_way_parity(unit, marks, contracts, settings)
    assert [trade["quantity"] for trade in proof["trades"]] == [2]
    assert proof["summary"]["cash_shortfall_rows"] == 0
    assert len(proof["skipped_entries"]) == 2


def test_partial_exit_releases_its_stored_margin_on_an_unmarkable_row() -> None:
    unit, marks, contracts = _make_unit(
        near=(50000.0,) * 3,
        entries=((0, 1), (0, 2)),
        margin=5000.0,
    )
    for row in unit["series"]:
        row.update(spread_volume=20.0, near_volume=20.0, far_volume=20.0)
    unit["series"][1].update(volume_eligible=False, entry_eligible=False, exit_eligible=True)
    proof = _assert_three_way_parity(unit, marks, contracts)
    assert [row["posted_margin_rub"] for row in proof["ledger"]] == [10000.0, 5000.0, 0.0]


def test_remaining_trade_close_mark_cannot_finance_an_earlier_reentry() -> None:
    unit, marks, contracts = _make_unit(
        near=(50000.0, 47000.0, 47000.0),
        entries=((0, 1), (0, 2), (1, 2)),
        margin=4000.0,
    )
    unit["trades"][1]["side"] = "short_spread"
    for row in unit["series"]:
        row.update(spread_volume=20.0, near_volume=20.0, far_volume=20.0)
    settings = ResearchSettings(initial_capital_rub=10000.0, entry_volume_cap_percent=5.0)
    proof = _assert_three_way_parity(unit, marks, contracts, settings)
    assert len(proof["trades"]) == 2
    assert len(proof["skipped_entries"]) == 1
    assert proof["skipped_entries"][0]["available_capital_rub"] < 4000.0
    row = proof["ledger"][0]
    assert (row["position"], row["gross_quantity"], row["net_quantity"], row["open_trades"]) == (
        0,
        2,
        0,
        2,
    )
    assert proof["ledger"][1]["event"].startswith("EXIT #1 + SKIP:")


def test_funding_applies_to_every_trade_live_at_clearing() -> None:
    unit, marks, contracts = _make_unit(
        near=(50000.0,) * 4,
        entries=((0, 3), (1, 3)),
        margin=5000.0,
    )
    for row in unit["series"]:
        row.update(spread_volume=20.0, near_volume=20.0, far_volume=20.0)
    unit["series"][2].update(funding_rub=10.0, funding_contracts=1)
    proof = _assert_three_way_parity(unit, marks, contracts)
    assert [(trade["quantity"], trade["funding_rub"]) for trade in proof["trades"]] == [
        (1, 10.0),
        (1, 10.0),
    ]
    assert proof["ledger"][2]["funding_rub"] == 20.0
    assert proof["series"][2]["funding_contracts"] == 2


def test_open_trade_capacity_is_identical_in_python_and_c99() -> None:
    unit, marks, contracts = _make_unit(
        near=(50000.0,) * 3,
        entries=tuple((0, 2) for _ in range(MAX_OPEN_TRADES + 1)),
        margin=100.0,
    )
    for row in unit["series"]:
        row.update(spread_volume=1.0, near_volume=1.0, far_volume=1.0)
    settings = ResearchSettings(
        initial_capital_rub=1_000_000.0,
        entry_volume_cap_percent=100.0,
        slippage_ticks=0.0,
    )
    proof = _assert_three_way_parity(unit, marks, contracts, settings)
    assert len(proof["trades"]) == MAX_OPEN_TRADES
    assert len(proof["skipped_entries"]) == 1
    assert "лимит одновременно открытых сделок" in proof["skipped_entries"][0]["reason"]


def test_summary_excess_over_lqdt_rub_is_the_trade_sum_estimate() -> None:
    """The summary card subtracts LQDT on entry margins from the trade-net sum.

    It stays a sum of per-trade estimates even though the period evaluation
    computes its excess from the whole account curve; both cards are rendered
    with distinct labels in the web ledger.
    """
    unit, marks, contracts = _make_unit((100.0, 101.0, 102.0, 103.0, 104.0), ((0, 3),))
    full = _assert_three_way_parity(unit, marks, contracts)
    summary = full["summary"]
    assert "excess_over_lqdt_rub" in summary
    assert "lqdt_on_margin_rub" in summary
    assert summary["excess_over_lqdt_rub"] == round(
        summary["net_rub"] - summary["lqdt_on_margin_rub"], 2
    )


_ZERO_COST_SETTINGS = ResearchSettings(slippage_ticks=0.0)


def _expected_quantity(budget: float, sizing: dict[str, Any]) -> int:
    """Recompute the engine's quantity from its own recorded per-pair terms."""
    return maximum_quantity(
        budget,
        sizing["margin_per_pair_rub"],
        {"exchange_clearing": sizing["entry_cost_per_pair_rub"]},
    )


def test_every_fill_budget_applies_the_same_day_lqdt_mark() -> None:
    """Every fill family sizes against the day's LQDT close mark (#468): the
    settled free cash accrues the day's growth before sizing. For next_open
    this is the owner-accepted formal look-ahead (decisions.md)."""
    unit_close, marks, contracts = _make_unit(
        (100.0, 100.0, 100.0, 100.0),
        ((1, 3),),
        marks=(1.0, 0.5, 0.5, 0.5),
        fill="next_close",
    )
    unit_open, _, _ = _make_unit(
        (100.0, 100.0, 100.0, 100.0),
        ((1, 3),),
        marks=(1.0, 0.5, 0.5, 0.5),
        fill="next_open",
    )
    close = _assert_three_way_parity(unit_close, marks, contracts, _ZERO_COST_SETTINGS)
    open_fill = _assert_three_way_parity(unit_open, marks, contracts, _ZERO_COST_SETTINGS)
    close_budget = close["trades"][0]["sizing"]["available_capital_rub"]
    open_budget = open_fill["trades"][0]["sizing"]["available_capital_rub"]
    assert close_budget == 15000.0  # 30000 x (0.5 / 1.0): the halving is applied at the fill
    assert open_budget == close_budget  # next_open uses the same day-close mark
    assert close["trades"][0]["quantity"] == _expected_quantity(
        close_budget, close["trades"][0]["sizing"]
    )
    assert open_fill["trades"][0]["quantity"] == _expected_quantity(
        open_budget, open_fill["trades"][0]["sizing"]
    )
    assert close["trades"][0]["quantity"] == open_fill["trades"][0]["quantity"]


def test_close_fill_growth_can_move_the_affordable_boundary() -> None:
    """A same-day LQDT rise raises the close-fill budget: the second entry
    sizes more spreads than the uncredited account value would allow."""
    unit, marks, contracts = _make_unit(
        (100.0, 100.0, 95.0, 100.0, 100.0),
        ((1, 2), (3, 4)),
        marks=(1.0, 1.0, 1.0, 2.0, 2.0),
        fill="next_close",
    )
    full = _assert_three_way_parity(unit, marks, contracts, _ZERO_COST_SETTINGS)
    first, second = full["trades"]
    ledger = full["ledger"]
    budget = second["sizing"]["available_capital_rub"]
    # Bar 3's fill credits bar 2's settled free cash with the day's doubling.
    credited = ledger[2]["account_value_rub"] + ledger[2]["free_cash_rub"] * (
        marks["2026-01-04"] / marks["2026-01-03"] - 1.0
    )
    assert budget == pytest.approx(min(full["initial_capital_rub"], credited))
    assert budget > ledger[2]["account_value_rub"]  # the credit moved the boundary
    assert second["quantity"] == _expected_quantity(budget, second["sizing"])
    assert first["quantity"] == _expected_quantity(
        first["sizing"]["available_capital_rub"], first["sizing"]
    )


def test_same_bar_close_exit_and_reentry_share_one_day_mark() -> None:
    """An exit and the re-entry on the same close bar both see that bar's LQDT
    mark: the re-entry budget = settled account + free-cash growth + exit net."""
    unit, marks, contracts = _make_unit(
        (100.0, 100.0, 99.0, 98.0),
        ((1, 2), (2, 3)),
        marks=(1.0, 1.0, 0.5, 0.5),
        fill="next_close",
    )
    full = _assert_three_way_parity(unit, marks, contracts, _ZERO_COST_SETTINGS)
    exiting, reentered = full["trades"]
    ledger = full["ledger"]
    budget = reentered["sizing"]["available_capital_rub"]
    exit_costs = sum(exiting["exit"]["costs"].values())
    credited = (
        ledger[1]["account_value_rub"]
        + ledger[1]["free_cash_rub"] * (marks["2026-01-03"] / marks["2026-01-02"] - 1.0)
        + ledger[2]["mark_pnl_rub"]
        - exit_costs
    )
    assert exiting["exit"]["date"] == reentered["entry"]["date"] == "2026-01-03"
    assert budget == pytest.approx(min(full["initial_capital_rub"], credited))
    assert budget < ledger[1]["account_value_rub"]  # the halving shrinks the re-entry
    assert reentered["quantity"] == _expected_quantity(budget, reentered["sizing"])


def test_close_fill_fall_can_veto_the_only_affordable_spread() -> None:
    """One-spread boundary, fall direction: a same-day LQDT collapse shrinks the
    budget below one spread's requirement, so the entry becomes an explained
    skip — for close-family and next_open fills alike (#468)."""
    unit_close, marks, contracts = _make_unit(
        (100.0, 100.0, 100.0, 100.0),
        ((1, 3),),
        marks=(1.0, 0.15, 0.15, 0.15),
        fill="next_close",
    )
    unit_open, _, _ = _make_unit(
        (100.0, 100.0, 100.0, 100.0),
        ((1, 3),),
        marks=(1.0, 0.15, 0.15, 0.15),
        fill="next_open",
    )
    close = _assert_three_way_parity(unit_close, marks, contracts, _ZERO_COST_SETTINGS)
    open_fill = _assert_three_way_parity(unit_open, marks, contracts, _ZERO_COST_SETTINGS)
    assert close["trades"] == []
    assert len(close["skipped_entries"]) == 1
    assert close["skipped_entries"][0]["available_capital_rub"] == pytest.approx(4500.0)
    assert close["trades"] == close_metrics_trades(unit_close, marks, contracts)
    assert open_fill["trades"] == []
    assert open_fill["skipped_entries"][0]["available_capital_rub"] == pytest.approx(4500.0)


def close_metrics_trades(
    unit: dict, marks: dict[str, float], contracts: dict
) -> list[dict[str, Any]]:
    return [
        {"quantity": t["quantity"]}
        for t in size_proof(
            deepcopy(unit), marks, _ZERO_COST_SETTINGS, contracts, metrics_only=True
        )["trades"]
    ]


@pytest.mark.parametrize(
    "near",
    [
        (50000.0, 50200.0, 50500.0, 50500.0, 50600.0),  # never underwater
        (50000.0, 47000.0, 50500.0, 50500.0, 50600.0),  # underwater mid-trade
    ],
)
def test_trade_sum_and_account_excess_coincide_without_lqdt_growth(near) -> None:
    """With a flat LQDT mark both excess cards measure the same ruble result.

    The trade-sum card (entry-margin hurdle) and the account card (matched LQDT on
    the whole curve) only diverge through LQDT growth on free cash and top-ups.
    """
    unit, marks, contracts = _make_unit(near=near, entries=((0, 2), (3, 4)))
    full = _assert_three_way_parity(unit, marks, contracts)
    summary = full["summary"]
    account_excess = (
        full["ledger"][-1]["account_value_rub"] - ResearchSettings().initial_capital_rub
    )
    assert summary["lqdt_on_margin_rub"] == 0
    assert summary["excess_over_lqdt_rub"] == summary["net_rub"] == pytest.approx(account_excess)
    assert (summary["cash_shortfall_rows"] > 0) == (near[1] < near[0])


def test_trade_sum_excess_subtracts_the_virtual_topup_hurdle_when_underwater() -> None:
    unit, marks, contracts = _make_unit(
        near=(50000.0, 47000.0, 50500.0, 50500.0, 50600.0),
        entries=((0, 2), (3, 4)),
        marks=(1.0, 1.01, 1.02, 1.03, 1.04),
    )
    summary = _assert_three_way_parity(unit, marks, contracts)["summary"]
    assert summary["cash_shortfall_rows"] > 0
    assert summary["excess_over_lqdt_rub"] < round(
        summary["net_rub"] - summary["lqdt_on_margin_rub"], 2
    )


def test_zero_cap_exit_stays_live_then_liquidates_across_later_bars() -> None:
    unit, marks, contracts = _make_unit(
        near=(50000.0, 50100.0, 50200.0, 50300.0, 50400.0),
        entries=((0, 1),),
        margin=5000.0,
    )
    for row, volume in zip(unit["series"], (100.0, 12.0, 40.0, 20.0, 40.0), strict=True):
        row.update(spread_volume=volume, near_volume=volume, far_volume=volume)
    unit["series"][1].update(funding_rub=10.0, funding_contracts=1)
    unit["series"][2].update(funding_rub=10.0, funding_contracts=1)

    proof = _assert_three_way_parity(unit, marks, contracts)
    trade = proof["trades"][0]
    assert trade["quantity"] == 5
    assert trade["planned_exit"]["date"] == unit["series"][1]["date"]
    assert [fill["date"] for fill in trade["exit_fills"]] == [
        unit["series"][2]["date"],
        unit["series"][3]["date"],
        unit["series"][4]["date"],
    ]
    assert [fill["quantity"] for fill in trade["exit_fills"]] == [2, 1, 2]
    assert [fill["remaining_quantity"] for fill in trade["exit_fills"]] == [3, 2, 0]
    assert [fill["kind"] for fill in trade["exit_fills"]] == ["partial", "partial", "final"]
    assert trade["closed_quantity"] == 5
    assert trade["remaining_quantity"] == 0
    assert trade["exit_liquidity_delay_bars"] == 3
    assert trade["funding_rub"] == 80.0
    assert [row["quantity"] for row in proof["ledger"]] == [5, 5, 3, 2, 0]
    assert proof["ledger"][1]["funding_rub"] == 50.0
    assert proof["ledger"][2]["funding_rub"] == 30.0
    assert proof["ledger"][1]["posted_margin_rub"] > 0
    assert proof["ledger"][1]["event"] is None
    assert proof["ledger"][2]["event"] == "PARTIAL EXIT #1: 2"
    assert proof["ledger"][4]["event"] == "FINAL EXIT #1: 2"


def test_competing_exits_share_fifo_capacity_for_34_plus_1_contracts() -> None:
    unit, marks, contracts = _make_unit(
        near=(50000.0, 50010.0, 50020.0, 50030.0, 50040.0),
        entries=((0, 2), (1, 2)),
        margin=5000.0,
    )
    for row, volume in zip(unit["series"], (680.0, 20.0, 12.0, 20.0, 680.0), strict=True):
        row.update(spread_volume=volume, near_volume=volume, far_volume=volume)
    settings = ResearchSettings(initial_capital_rub=180000.0, entry_volume_cap_percent=5.0)

    proof = _assert_three_way_parity(unit, marks, contracts, settings)
    first, second = proof["trades"]
    assert [first["quantity"], second["quantity"]] == [34, 1]
    assert proof["ledger"][2]["volume_cap"] == 0
    assert proof["ledger"][2]["exit_contracts"] == 0
    assert proof["ledger"][2]["quantity"] == 35
    assert [fill["quantity"] for fill in first["exit_fills"]] == [1, 33]
    assert [fill["date"] for fill in first["exit_fills"]] == [
        unit["series"][3]["date"],
        unit["series"][4]["date"],
    ]
    assert [fill["quantity"] for fill in second["exit_fills"]] == [1]
    assert second["exit_fills"][0]["date"] == unit["series"][4]["date"]
    assert proof["ledger"][3]["event"] == "PARTIAL EXIT #1: 1"
    assert proof["ledger"][3]["quantity"] == 34
    assert proof["ledger"][4]["event"] == "FINAL EXIT #1: 33 + FINAL EXIT #2: 1"
    assert proof["ledger"][4]["quantity"] == 0


def test_unfilled_remainder_is_terminally_marked_but_not_reported_as_executed() -> None:
    unit, marks, contracts = _make_unit(
        near=(50000.0, 50100.0, 50200.0, 50300.0),
        entries=((0, 1),),
        margin=5000.0,
    )
    for row, volume in zip(unit["series"], (100.0, 12.0, 20.0, 12.0), strict=True):
        row.update(spread_volume=volume, near_volume=volume, far_volume=volume)
    unit["series"][2].update(funding_rub=10.0, funding_contracts=1)

    proof = _assert_three_way_parity(unit, marks, contracts)
    trade = proof["trades"][0]
    assert trade["quantity"] == 5
    assert trade["closed_quantity"] == 1
    assert trade["remaining_quantity"] == 4
    assert trade["liquidity_unfilled_quantity"] == 4
    assert trade["open_at_end"] is True
    assert [fill["quantity"] for fill in trade["exit_fills"]] == [1, 4]
    assert [fill["executed"] for fill in trade["exit_fills"]] == [True, False]
    assert [fill["kind"] for fill in trade["exit_fills"]] == ["partial", "terminal_mark"]
    assert trade["exit_fills"][-1]["costs"] == {}
    assert trade["funding_rub"] == 40.0
    assert proof["summary"]["closed_trades"] == 0
    assert proof["summary"]["open_positions"] == 1
