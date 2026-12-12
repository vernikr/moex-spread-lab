"""Stepwise exact-cover TWR, matched-LQDT ruble excess, and C99 ScalarWindow parity (#416)."""

from __future__ import annotations

import math
from copy import deepcopy
from datetime import date, timedelta
from typing import Any
from unittest.mock import patch

import pytest

from moex_spread_lab.accounting.position_sizing import AUTO_SIZING, SizingOptions, size_proof
from moex_spread_lab.core.settings import EvaluationSplit, ResearchSettings
from moex_spread_lab.proof import evaluation
from moex_spread_lab.proof.proof_kernel import METHOD, measure_scalar_train


def _iso_days(count: int, *, step_days: int = 1) -> list[str]:
    start = date(2025, 1, 1)
    return [(start + timedelta(days=i * step_days)).isoformat() for i in range(count)]


def _auto_proof(
    dates: list[str],
    values: list[float],
    margins: list[float],
    *,
    initial: float = 100_000.0,
) -> dict[str, Any]:
    ledger = [
        {
            "date": day,
            "account_value_rub": val,
            "posted_margin_rub": margin,
            "free_cash_rub": val - margin,
            "cash_shortfall": (val - margin) < -1e-6,
            "cumulative_net_rub": val - initial,
        }
        for day, val, margin in zip(dates, values, margins, strict=True)
    ]
    return {
        "selection": {"sizing": AUTO_SIZING},
        "sizing": {"initial_capital_rub": initial},
        "ledger": ledger,
        "trades": [],
    }


def _spread_unit(near: tuple[float, ...], entries: tuple[tuple[int, int], ...], margin: float):
    days = _iso_days(len(near), step_days=30)
    rows = [
        {
            "date": d,
            "near": n,
            "far": 50_000.0,
            "spread": n - 50_000.0,
            "near_open": n,
            "far_open": 50_000.0,
            "volume_eligible": True,
            "spread_volume": 1_000_000,
            "near_volume": 1_000_000,
            "far_volume": 1_000_000,
            "funding_rub": None,
            "funding_contracts": 0,
        }
        for d, n in zip(days, near, strict=True)
    ]
    trades = [
        {
            "number": idx,
            "quantity": 1,
            "side": "long_spread",
            "entry": {
                "date": days[a],
                "near_price": near[a],
                "far_price": 50_000.0,
                "spread_fill": near[a] - 50_000.0,
                "costs": {},
            },
            "exit": {
                "date": days[b],
                "near_price": near[b],
                "far_price": 50_000.0,
                "spread_fill": near[b] - 50_000.0,
                "costs": {},
            },
        }
        for idx, (a, b) in enumerate(entries, 1)
    ]
    proof = {
        "run_id": "unit-twr",
        "universe": "pair_screen",
        "selection": {
            "universe": "pair_screen",
            "strategy": "mean_reversion",
            "parameters": {},
            "fill": "next_open",
        },
        "instrument": {
            "near": "SiH6",
            "far": "SiM6",
            "lot_size": 1,
            "family": "quarterly_same_asset",
        },
        "contract": {},
        "window": {},
        "series": rows,
        "trades": [
            {
                **t,
                "margin_rub": margin,
                "open_at_end": False,
                "signal": {"kind": "synthetic", "date": t["entry"]["date"]},
            }
            for t in trades
        ],
        "summary": {},
        "notes": [],
    }
    marks = {d: 100.0 * (1.015**i) for i, d in enumerate(days)}
    spec = {
        "tick_size": 1.0,
        "tick_value": 1.0,
        "initial_margin": margin,
        "tariff_group": "stock",
    }
    return proof, marks, {"SiH6": {"secid": "SiH6", **spec}, "SiM6": {"secid": "SiM6", **spec}}


def test_zero_ulp_parity_when_no_shortfall_occurs():
    assert METHOD == "annual-excess.v2"
    days = ["2024-01-01", "2024-07-02", "2025-01-01"]
    proof = _auto_proof(days, [100_000.0, 108_500.0, 121_000.0], [40_000.0, 40_000.0, 0.0])
    marks = {"2024-01-01": 100.0, "2024-07-02": 106.0, "2025-01-01": 112.36}
    full_split = EvaluationSplit.from_dates(days, 0)
    val_split = EvaluationSplit.from_dates(days, 25)

    res = evaluation.annualized_returns(proof, marks, full_split)
    v1_exact = evaluation.annualize(100_000.0, 121_000.0, 100.0, 112.36, "2024-01-01", "2025-01-01")
    assert isinstance(v1_exact, dict)
    # 0-ULP bit-exact equality when D_t == 0 across the entire ledger
    assert res["strategy_annualized_pct"] == v1_exact["strategy_annualized_pct"]
    assert res["lqdt_annualized_pct"] == v1_exact["lqdt_annualized_pct"]
    assert res["annualized_excess_pp"] == v1_exact["annualized_excess_pp"]

    _, _, train_x, val_x = evaluation.period_evaluation(proof, marks, val_split)
    assert train_x == 108_500.0 - 100_000.0 * (106.0 / 100.0)
    assert val_x == 121_000.0 - 108_500.0 * (112.36 / 106.0)

    checks = evaluation.account_checks(proof)
    assert checks == {
        "cash_shortfall_rows": 0,
        "first_cash_shortfall_date": None,
        "minimum_free_cash_rub": 60_000.0,
        "underwater_episodes": 0,
        "max_underwater_bars": 0,
        "max_underwater_sessions": 0,
        "max_virtual_topup_rub": 0.0,
    }


def test_stepwise_exact_cover_twr_dilutes_recovery_after_cash_shortfall():
    days = ["2025-01-01", "2025-07-02", "2026-01-01"]
    # C_0 = 100k, margin M = 80k.
    # Bar 1: V_1 = 60k -> F_1 = -20k -> D_1 = 20k.
    #   Above margin (100k -> 80k): 0.80; underwater (80k -> 60k on M=80k): exp(-20/80) = exp(-0.25).
    # Bar 2: V_2 = 90k -> discrete recovery on committed base 80k: (90k+20k)/(60k+20k) = 1.375.
    # Linked TWR over 365 days: G = 0.80 * exp(-0.25) * 1.375 = 1.10 * exp(-0.25),
    # strictly penalized below an un-shortfalled -10% trajectory ([100k, 90k, 90k]).
    proof = _auto_proof(days, [100_000.0, 60_000.0, 90_000.0], [80_000.0, 80_000.0, 0.0])
    no_shortfall = _auto_proof(days, [100_000.0, 90_000.0, 90_000.0], [0.0, 0.0, 0.0])
    marks = {"2025-01-01": 100.0, "2025-07-02": 105.0, "2026-01-01": 110.0}
    split = EvaluationSplit.from_dates(days, 0)
    res = evaluation.annualized_returns(proof, marks, split)
    clean_res = evaluation.annualized_returns(no_shortfall, marks, split)
    expected_pct = (1.10 * math.exp(-0.25) - 1.0) * 100.0
    assert res["calendar_days"] == 365
    assert res["strategy_annualized_pct"] == pytest.approx(expected_pct, abs=1e-11)
    assert res["strategy_annualized_pct"] < clean_res["strategy_annualized_pct"]
    assert res["lqdt_annualized_pct"] == pytest.approx(10.0, abs=1e-11)
    assert res["annualized_excess_pp"] == pytest.approx(expected_pct - 10.0, abs=1e-11)
    assert res["cash_shortfall"] is True


def test_total_wipeout_zero_and_negative_wealth_and_recovery_stay_finite_and_ordered():
    days = ["2025-01-01", "2025-05-01", "2025-09-01", "2026-01-01"]
    marks = dict(zip(days, [100.0, 104.0, 108.0, 112.0], strict=True))
    split = EvaluationSplit.from_dates(days, 0)

    proof_mild = _auto_proof(
        days,
        [100_000.0, 0.0, -25_000.0, 15_000.0],
        [80_000.0, 80_000.0, 80_000.0, 0.0],
    )
    proof_deep = _auto_proof(
        days,
        [100_000.0, 0.0, -120_000.0, 15_000.0],
        [80_000.0, 80_000.0, 80_000.0, 0.0],
    )
    proof_flat_dead = _auto_proof(
        days,
        [100_000.0, 0.0, -25_000.0, -25_000.0],
        [80_000.0, 80_000.0, 0.0, 0.0],
    )

    res_mild = evaluation.annualized_returns(proof_mild, marks, split)
    res_deep = evaluation.annualized_returns(proof_deep, marks, split)
    res_dead = evaluation.annualized_returns(proof_flat_dead, marks, split)

    for res in (res_mild, res_deep, res_dead):
        assert "reason" not in res
        assert math.isfinite(res["strategy_annualized_pct"])
        assert math.isfinite(res["annualized_excess_pp"])
        assert res["strategy_annualized_pct"] > -100.0

    assert res_deep["strategy_annualized_pct"] < res_mild["strategy_annualized_pct"]
    assert res_dead["strategy_annualized_pct"] < res_mild["strategy_annualized_pct"]


def test_multi_episode_underwater_account_checks_and_intraday_sessions():
    dates = [
        "2025-01-01",
        "2025-01-02",
        "2025-01-03",
        "2025-01-04",
        "2025-01-04",
        "2025-01-05",
        "2025-01-06",
    ]
    values = [100_000.0, 70_000.0, 95_000.0, 60_000.0, 55_000.0, 65_000.0, 102_000.0]
    margins = [80_000.0, 80_000.0, 80_000.0, 80_000.0, 80_000.0, 80_000.0, 0.0]
    proof = _auto_proof(dates, values, margins)
    checks = evaluation.account_checks(proof)
    assert checks == {
        "cash_shortfall_rows": 4,
        "first_cash_shortfall_date": "2025-01-02",
        "minimum_free_cash_rub": -25_000.0,
        "underwater_episodes": 2,
        "max_underwater_bars": 3,
        "max_underwater_sessions": 2,
        "max_virtual_topup_rub": 25_000.0,
    }


def test_matched_lqdt_ruble_excess_preserves_exact_split_identity():
    days = _iso_days(8, step_days=45)
    values = [100_000.0, 65_000.0, 50_000.0, 92_000.0, 70_000.0, -10_000.0, 40_000.0, 88_000.0]
    margins = [80_000.0, 80_000.0, 80_000.0, 80_000.0, 80_000.0, 80_000.0, 0.0, 0.0]
    proof = _auto_proof(days, values, margins)
    marks = {d: 100.0 * (1.018**i) for i, d in enumerate(days)}

    full_split = EvaluationSplit.from_dates(days, 0)
    _, _, full_excess, _ = evaluation.period_evaluation(proof, marks, full_split)
    passive_excess = values[-1] - 100_000.0 * (marks[days[-1]] / marks[days[0]])
    # Extra virtual top-up capital carries positive LQDT opportunity cost -> strictly lower excess
    assert full_excess < passive_excess

    curve = evaluation.excess_curve(proof, marks)
    assert curve[days[-1]] == pytest.approx(full_excess, abs=1e-9)

    for pct in (15, 25, 35, 50):
        split = EvaluationSplit.from_dates(days, pct)
        _, _, train_x, val_x = evaluation.period_evaluation(proof, marks, split)
        anchor_day = split.training[-1]
        compounded = train_x * (marks[days[-1]] / marks[anchor_day]) + val_x
        assert compounded == pytest.approx(full_excess, abs=1e-8)


@pytest.mark.parametrize("val_pct", [0, 25])
@pytest.mark.parametrize(
    "near",
    [
        (50_000.0, 43_500.0, 46_000.0, 51_500.0, 51_500.0, 52_000.0),
        (50_000.0, 36_000.0, 34_000.0, 42_000.0, 44_000.0, 45_000.0),
    ],
)
def test_c99_scalar_window_matches_python_and_vectorized_on_underwater_books(
    val_pct: int, near: tuple[float, ...]
):
    base, marks, contracts = _spread_unit(near, entries=((0, 4),), margin=8_000.0)
    settings = ResearchSettings(initial_capital_rub=100_000.0, validation_percent=val_pct)
    split = EvaluationSplit.from_dates(marks, val_pct)
    train_only = EvaluationSplit.from_dates(split.training, 0)

    train_bounds = (split.training[0], split.training[-1])
    with patch("moex_spread_lab.accounting.position_sizing.size_proof_fast_c", return_value=False):
        py_proof = size_proof(deepcopy(base), marks, settings, contracts)
    vec_proof = size_proof(deepcopy(base), marks, settings, contracts)
    scalar_proof = size_proof(
        deepcopy(base),
        marks,
        settings,
        contracts,
        options=SizingOptions(metrics_only=True, scalar_summary=train_bounds),
    )

    assert py_proof["summary"]["cash_shortfall_rows"] > 0
    py_rates = evaluation.annualized_returns(py_proof, marks, train_only)
    vec_rates = evaluation.annualized_returns(vec_proof, marks, train_only)
    scalar_meas = measure_scalar_train(scalar_proof, marks, split, settings)

    for key in ("strategy_annualized_pct", "lqdt_annualized_pct", "annualized_excess_pp"):
        assert vec_rates[key] == pytest.approx(py_rates[key], abs=1e-11)
        assert scalar_meas[key] == pytest.approx(py_rates[key], abs=1e-11)

    assert scalar_meas["utility"] == pytest.approx(py_rates["annualized_excess_pp"], abs=1e-11)
    assert vec_proof["summary"] == py_proof["summary"]
    assert evaluation.account_checks(vec_proof) == evaluation.account_checks(py_proof)

    _, _, py_train_x, _ = evaluation.period_evaluation(py_proof, marks, split)
    # The scalar fast path rounds the ruble excess to 2 decimals by design
    # (presentation precision); the Python vectorized path keeps full precision.
    assert scalar_meas["excess_rub"] == pytest.approx(round(py_train_x, 2), abs=1e-9)
