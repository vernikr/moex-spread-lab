"""Quote gate parity: the classic engine, the Python repeated-intents scan and the C kernel (#602).

A bar without both fill quotes is never a decision bar. The classic step engine holds on
such a bar (`_step_row_decision`), the Python repeated scan skips it, and the C kernel is
only eligible when every bar has quotes, so it must decline a window with gaps.
"""

from __future__ import annotations

import datetime as dt
import random
from typing import Any

import pytest

from moex_spread_lab.strategies.pair_mean_reversion.engine import run_mean_reversion_baseline
from moex_spread_lab.strategies.pair_mean_reversion.fast_scan import (
    compute_rolling_z,
    load_fastcore,
    parse_baseline_params,
    row_quote_ok,
    try_fast_intents_scan,
)

START = dt.date(2026, 1, 1)
LOOKBACK = 6
ENTRY_Z = 1.0
EXIT_Z = 0.2


def _series(count: int, seed: int, gap_every: int | None) -> dict[str, Any]:
    rng = random.Random(seed)
    spread = 100.0
    rows: list[dict[str, Any]] = []
    for index in range(count):
        spread += rng.gauss(0.0, 2.0) - 0.15 * (spread - 100.0)
        if 40 <= index < 52:
            spread -= 25.0  # a sustained dislocation so signals persist
        near_close = 100.0 + index * 0.01
        gap = gap_every is not None and index % gap_every == gap_every - 1
        rows.append(
            {
                "date": (START + dt.timedelta(days=index)).isoformat(),
                "near_open": 0.0 if gap else near_close,
                "far_open": 100.0,
                "near_close": 0.0 if gap else near_close,
                "far_close": 100.0,
                "spread_ticks": spread,
                "benchmark_price": 1000.0,
                "benchmark_source_kind": "observed",
            }
        )
    contract = {"initial_margin": 100, "tick_value": 1, "tick_size": 1, "lot_size": 1}
    return {
        "rows": rows,
        "contracts": {"N": contract, "F": contract},
        "near": "N",
        "far": "F",
        "provenance": {},
    }


def _z(series: dict[str, Any], delay: int) -> list[float | None]:
    rows = series["rows"]
    return compute_rolling_z(
        [float(row["spread_ticks"]) for row in rows], LOOKBACK, delay, [True] * len(rows)
    )


def _entry_indices(trades: list[dict[str, Any]], rows: list[dict[str, Any]]) -> list[int]:
    dates = {row["date"]: index for index, row in enumerate(rows)}
    return [dates[trade["entry_date"]] for trade in trades]


def _first_cycle(trades: list[dict[str, Any]]) -> tuple[str, str, str] | None:
    if not trades:
        return None
    first = min(trades, key=lambda trade: trade["entry_date"])
    return first["direction"], first["entry_date"], first["exit_date"]


def _delay(fill: str) -> int:
    # The engine accepts a zero delay only for the close fill of a diagnostic baseline.
    return 0 if fill == "close" else 1


@pytest.mark.parametrize("seed", [4, 5, 6])
@pytest.mark.parametrize("fill", ["close", "open"])
def test_classic_engine_and_repeated_scan_never_enter_on_an_unquoted_bar(
    seed: int, fill: str
) -> None:
    series = _series(90, seed, gap_every=7)
    rows = series["rows"]
    delay = _delay(fill)
    z = _z(series, delay)
    common = {
        "lookback": LOOKBACK,
        "entry_z": ENTRY_Z,
        "exit_z": EXIT_Z,
        "quantity": 1,
        "fill": fill,
        "decision_delay_bars": delay,
        "analysis_role": "diagnostic_only",
    }
    classic = run_mean_reversion_baseline(series, **common)
    repeated = run_mean_reversion_baseline(
        series, **common, sizing_intents=True, metrics_only=True, precomputed_z=z
    )
    use_open = fill == "open"
    for trades in (classic["trades"], repeated["trades"]):
        for index in _entry_indices(trades, rows):
            assert row_quote_ok(rows[index], use_open), f"entry on unquoted bar {index}"
    assert classic["trades"], "fixture should produce at least one classic trade"
    assert repeated["trades"], "fixture should produce at least one repeated trade"
    assert _first_cycle(classic["trades"]) == _first_cycle(repeated["trades"])


@pytest.mark.parametrize("seed", [4, 5])
def test_c_kernel_declines_a_window_with_unquoted_bars(seed: int) -> None:
    if load_fastcore() is None:
        pytest.skip("C kernel not built")
    series = _series(90, seed, gap_every=7)
    z = _z(series, 0)
    params = parse_baseline_params(
        {
            "lookback": LOOKBACK,
            "entry_z": ENTRY_Z,
            "exit_z": EXIT_Z,
            "quantity": 1,
            "fill": "close",
            "analysis_role": "diagnostic_only",
            "sizing_intents": True,
            "metrics_only": True,
            "precomputed_z": z,
        }
    )
    result = try_fast_intents_scan(series["rows"], params, 1.0, 1.0, 1.0)
    assert result is None
