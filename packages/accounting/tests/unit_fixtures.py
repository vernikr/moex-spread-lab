"""Canonical synthetic unit builder and direct-kernel helper shared by the sizing suites."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from moex_spread_lab.core import _fastcore_loader as loader


def unit_proof(
    near=(50000.0, 49000.0, 49000.0, 49200.0),
    entries=((0, 1), (2, 3)),
    *,
    margin: float = 5000.0,
    marks: tuple[float, ...] | None = None,
    fill: str = "next_open",
) -> tuple[dict[str, Any], dict[str, float], dict[str, dict[str, Any]]]:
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

    def fill_at(idx: int) -> dict[str, Any]:
        return {
            "date": days[idx],
            "near_price": near[idx],
            "far_price": 50000.0,
            "spread_fill": near[idx] - 50000.0,
            "costs": {},
        }

    trades = [
        {
            "number": number,
            "quantity": 1,
            "side": "long_spread",
            "entry": fill_at(a),
            "exit": fill_at(b),
            "margin_rub": margin,
            "open_at_end": False,
            "signal": {"kind": "synthetic", "date": days[a]},
        }
        for number, (a, b) in enumerate(entries, 1)
    ]
    unit = {
        "run_id": "unit-intents",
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


def direct_kernel_metrics(exit_eligible: list[int], volume_caps: list[int], initial: float) -> Any:
    """Direct C99 `size_proof_metrics` call on the canonical six-bar kernel fixture."""
    from array import array

    fastcore = loader.load_fastcore()
    if fastcore is None:
        return None
    dates = [f"2026-01-0{i + 1}" for i in range(6)]
    rows = [{"funding_rub": None, "funding_contracts": 0} for _ in range(6)]
    specs = [(0, 1, 3, 1, False, 10.0, 12.0, 2500.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0)]
    return fastcore.size_proof_metrics(
        dates,
        array("d", [100.0] * 6),
        array("d", [0.0] * 6),
        array("d", [1.0] * 6),
        array("d", [1000.0] * 6),
        array("B", [1] * 6),
        array("B", [1] * 6),
        array("B", exit_eligible),
        array("i", volume_caps),
        rows,
        specs,
        initial,
        False,
        True,
    )
