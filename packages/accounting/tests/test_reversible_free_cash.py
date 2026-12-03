"""Reversible negative free-cash gating and C99 fill-wealth parity (max-affordable.v4)."""

from __future__ import annotations

from array import array
from copy import deepcopy
from datetime import date, timedelta
from unittest.mock import patch

import pytest

from moex_spread_lab.accounting.costs import lqdt_overlay_values
from moex_spread_lab.accounting.position_sizing import SIZING_POLICY, size_proof
from moex_spread_lab.accounting.sizing_fast import Terms, size_proof_fast_c
from moex_spread_lab.core import _fastcore_loader as loader
from moex_spread_lab.core.settings import ResearchSettings
from moex_spread_lab.core.w0 import W0Error


def _make_unit(
    near: tuple[float, ...],
    entries: tuple[tuple[int, int], ...],
    *,
    margin: float = 5000.0,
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
            "fill": "next_open",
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
    return unit, dict.fromkeys(days, 1.0), contracts


def _assert_three_way_parity(unit: dict, marks: dict[str, float], contracts: dict) -> dict:
    settings = ResearchSettings()
    full = size_proof(deepcopy(unit), marks, settings, contracts, metrics_only=False)
    c_metrics = size_proof(deepcopy(unit), marks, settings, contracts, metrics_only=True)
    with patch("moex_spread_lab.accounting.position_sizing.load_fastcore", return_value=None):
        py_metrics = size_proof(deepcopy(unit), marks, settings, contracts, metrics_only=True)

    assert full["sizing"]["policy"] == SIZING_POLICY == "max-affordable.v4"
    assert full["summary"]["ledger_reconciliation_rub"] == 0.0
    assert [t["quantity"] for t in full["trades"]] == [t["quantity"] for t in c_metrics["trades"]]
    assert [t["quantity"] for t in full["trades"]] == [t["quantity"] for t in py_metrics["trades"]]
    assert [t["net_rub"] for t in full["trades"]] == [t["net_rub"] for t in c_metrics["trades"]]
    for r_full, r_c, r_py in zip(
        full["ledger"], c_metrics["ledger"], py_metrics["ledger"], strict=True
    ):
        for key in ("date", "cumulative_net_rub", "account_value_rub", "cash_shortfall"):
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
    # then LQDT triples at end of bar 2 (marks2[days2[2]] = 3.0 -> ~6.86k free cash),
    # so bar 3 causally sees ~6.86k > 5k and opens 1 spread!
    unit2, _, contracts2 = _make_unit(
        near=(50000.0, 44500.0, 44500.0, 44500.0, 44600.0),
        entries=((0, 1), (2, 3), (3, 4)),
    )
    days2 = [r["date"] for r in unit2["series"]]
    marks2 = {days2[0]: 1.0, days2[1]: 1.0, days2[2]: 3.0, days2[3]: 3.0, days2[4]: 3.0}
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


def test_c99_unconditional_fill_wealth_update_when_exit_has_no_costs() -> None:
    fastcore = loader.load_fastcore()
    assert fastcore is not None
    dates = [f"2026-01-0{i + 1}" for i in range(4)]
    rows = [{"funding_rub": None, "funding_contracts": 0} for _ in range(4)]
    # Trade 0 is funding_only + open_at_end on bar 1 (so has_exit_costs == 0 in C99) with +6000 gain,
    # followed by same-bar candidate 1 on bar 1 requiring 34000 (initial=35000, start wealth=29000 -> 35000).
    specs = [
        (0, 0, 1, 1, True, 0.0, 6000.0, 5000.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0),
        (1, 1, 3, 1, False, 0.0, 100.0, 34000.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0),
    ]
    _ledger, accepted = fastcore.size_proof_metrics(
        dates,
        array("d", [1.0, 1.0, 1.0, 1.0]),
        array("d", [0.0, 6000.0, 0.0, 100.0]),
        array("d", [1.0, 1.0, 1.0, 1.0]),
        array("d", [5000.0, 34000.0, 34000.0, 34000.0]),
        array("B", [1, 1, 1, 1]),
        array("B", [1, 1, 1, 1]),
        array("B", [1, 1, 1, 1]),
        rows,
        specs,
        35000.0,
        True,  # funding_only=True -> open_at_end trade has_exit_costs == 0
        False,
        0,
        3,
    )
    # Trade 0 (7 spreads) loses -1000/spread = -7000 -> wealth = 28000 (< 34000).
    # Trade 1 (5 spreads, open_at_end=True under funding_only=True -> has_exit_costs == 0)
    # gains +1500/spread = +7500 on bar 2 -> fill_wealth = 35500 -> capped at 35000 >= 34000,
    # so same-bar Trade 2 on bar 2 opens 1 spread!
    specs_loss_then_gain = [
        (0, 0, 1, 1, False, 0.0, -1000.0, 5000.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0),
        (1, 1, 2, 1, True, 0.0, 1500.0, 5000.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0),
        (2, 2, 3, 1, False, 0.0, 0.0, 34000.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0),
    ]
    _ledger2, accepted2 = fastcore.size_proof_metrics(
        dates,
        array("d", [1.0, 1.0, 1.0, 1.0]),
        array("d", [0.0, -1000.0, 1500.0, 0.0]),
        array("d", [1.0, 1.0, 1.0, 1.0]),
        array("d", [5000.0, 5000.0, 34000.0, 34000.0]),
        array("B", [1, 1, 1, 1]),
        array("B", [1, 1, 1, 1]),
        array("B", [1, 1, 1, 1]),
        rows,
        specs_loss_then_gain,
        35000.0,
        True,
        False,
        0,
        3,
    )
    assert len(accepted) == 2
    assert len(accepted2) == 3
    assert accepted2[2][1] == 1


def test_lqdt_overlay_exposes_per_step_free_values() -> None:
    overlay = lqdt_overlay_values(100.0, [0.0, -150.0, -90.0], [0.0, 40.0, 0.0], [1.0, 1.1, 1.21])
    assert overlay.free_values == pytest.approx((100.0, -80.0, 20.0))
    assert list(overlay.values) == pytest.approx([100.0, -40.0, 20.0])


def test_duplicate_entry_dates_fail_closed_in_every_engine() -> None:
    """Two signals on one date cannot share a finite account: no silent overwrite."""
    unit, marks, contracts = _make_unit(
        (100.0, 101.0, 102.0, 103.0, 104.0, 105.0, 106.0),
        ((0, 2), (0, 3)),
    )
    settings = ResearchSettings()
    message = "Два входа сигнала на одну дату"
    with pytest.raises(W0Error, match=message):
        size_proof(deepcopy(unit), marks, settings, contracts, metrics_only=False)
    with pytest.raises(W0Error, match=message):
        size_proof(deepcopy(unit), marks, settings, contracts, metrics_only=True)
    with (
        patch("moex_spread_lab.accounting.position_sizing.load_fastcore", return_value=None),
        pytest.raises(W0Error, match=message),
    ):
        size_proof(deepcopy(unit), marks, settings, contracts, metrics_only=True)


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
