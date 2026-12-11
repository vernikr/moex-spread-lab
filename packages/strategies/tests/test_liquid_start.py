"""Liquid start on the pair plugin: warmup feeds the z-score, trading starts flat at L (#602)."""

from __future__ import annotations

import datetime as dt

import pytest

from moex_spread_lab.core.contracts import WindowSnapshot
from moex_spread_lab.core.w0 import W0Error
from moex_spread_lab.strategies.pair_mean_reversion.plugin import (
    LIQUID_START_KEY,
    PairMeanReversionPlugin,
    liquid_start_index,
)

LOOKBACK = 20
PARAMS = {"lookback": LOOKBACK, "entry_z": 1.0, "exit_z": 0.2}
CONTRACTS = {
    "A": {"tick_value": 10.0, "tick_size": 1.0, "lot_size": 1},
    "B": {"tick_value": 5.0, "tick_size": 1.0, "lot_size": 1},
}


def _rows(count: int, *, drop_at: int | None = None) -> tuple[dict, ...]:
    """Mean-reverting spread; optional sharp drop at ``drop_at`` to trigger an entry there."""
    start = dt.date(2026, 1, 1)
    rows = []
    for index in range(count):
        spread = 100.0 + (1.5 if index % 2 else -1.5)
        if drop_at is not None and index >= drop_at:
            spread -= 25.0
        rows.append(
            {
                "date": (start + dt.timedelta(days=index)).isoformat(),
                "session_date": (start + dt.timedelta(days=index)).isoformat(),
                "spread_ticks": spread,
                "near_open": 100.0,
                "far_open": 100.0,
                "near_close": 100.0 + index * 0.0,
                "far_close": 100.0,
                "near_volume": 10_000,
                "far_volume": 10_000,
                "benchmark_price": 1000.0,
                "benchmark_mark_date": (start + dt.timedelta(days=index)).isoformat(),
                "benchmark_mark_kind": "daily_close_same_date",
                "price_proxy_kind": "candle_close",
            }
        )
    return tuple(rows)


def _window(rows: tuple[dict, ...], extra: dict | None = None) -> WindowSnapshot:
    return WindowSnapshot(
        universe="pair_screen",
        pair="A/B",
        near="A",
        far="B",
        timeframe="1d",
        rows=rows,
        contracts=CONTRACTS,
        extra={"provenance": {}, **(extra or {})},
    )


def _entries(window: WindowSnapshot) -> list[str]:
    run = PairMeanReversionPlugin().evaluate_intents(window, PARAMS, "reference_same_bar")
    return [str(item["entry_date"]) for item in run.intents]


def test_absent_key_is_the_whole_window_so_existing_results_are_unchanged() -> None:
    rows = _rows(120, drop_at=90)
    plain = PairMeanReversionPlugin().evaluate_intents(_window(rows), PARAMS, "reference_same_bar")
    keyed = PairMeanReversionPlugin().evaluate_intents(
        _window(rows, {LIQUID_START_KEY: 0}), PARAMS, "reference_same_bar"
    )
    assert plain.intents == keyed.intents


def test_no_entry_before_the_liquid_start_and_the_account_starts_flat_there() -> None:
    rows = _rows(160, drop_at=40)  # a signal exists long before L
    start = 100
    entries = _entries(_window(rows, {LIQUID_START_KEY: start}))
    assert entries, "the post-drop spread should generate at least one entry after L"
    assert all(day >= rows[start]["date"] for day in entries)


def test_warmup_before_l_makes_an_entry_possible_on_the_first_liquid_bar() -> None:
    # The spread drops at index 100 == L. The z-score at L needs bars 0..99 for its
    # rolling window: with them the entry can fire on L; without them it cannot.
    rows = _rows(130, drop_at=100)
    start = 100
    with_warmup = _entries(_window(rows, {LIQUID_START_KEY: start}))
    without_warmup = _entries(_window(rows[start:]))
    assert rows[start]["date"] in with_warmup
    assert rows[start]["date"] not in without_warmup
    # Without warmup the z-score has no history until LOOKBACK bars into the slice, so any
    # entry must come no earlier than that. This is the exact floor, not a vacuous bound.
    assert all(day >= rows[start + LOOKBACK]["date"] for day in without_warmup)


def test_liquid_start_index_is_validated() -> None:
    rows = _rows(10)
    for bad in (-1, 10, 1.5, True, "3"):
        with pytest.raises(W0Error):
            liquid_start_index(_window(rows, {LIQUID_START_KEY: bad}))
    assert liquid_start_index(_window(rows)) == 0
    assert liquid_start_index(_window(rows, {LIQUID_START_KEY: 9})) == 9


def _random_rows(count: int, seed: int) -> tuple[dict, ...]:
    import random

    rng = random.Random(seed)
    rows = list(_rows(count))
    spread = 100.0
    for index, row in enumerate(rows):
        spread += rng.gauss(0.0, 2.0) - 0.15 * (spread - 100.0)
        row["spread_ticks"] = spread + (-30.0 if 60 <= index < 75 else 0.0)
    return tuple(rows)


@pytest.mark.parametrize("start", [0, 1, 19, 20, 21, 40, 79, 100])
@pytest.mark.parametrize("seed", [1, 2, 3])
def test_c_kernel_matches_python_fallback_on_liquid_slices(start: int, seed: int) -> None:
    from unittest.mock import patch

    from moex_spread_lab.strategies.pair_mean_reversion import fast_scan

    assert fast_scan.load_fastcore() is not None, "C kernel must be built for this parity test"
    rows = _random_rows(170, seed)
    window = _window(rows, {LIQUID_START_KEY: start})
    native = PairMeanReversionPlugin().evaluate_intents(window, PARAMS, "reference_same_bar")
    with patch.object(fast_scan, "load_fastcore", return_value=None):
        fallback = PairMeanReversionPlugin().evaluate_intents(window, PARAMS, "reference_same_bar")
    assert native.intents == fallback.intents
    assert all(item["entry_date"] >= rows[start]["date"] for item in native.intents)


def test_negative_decision_start_is_rejected_by_python_params() -> None:
    from moex_spread_lab.strategies.pair_mean_reversion.fast_scan import parse_baseline_params
    from moex_spread_lab.strategies.pair_mean_reversion.series_builder import AnalyticsError

    with pytest.raises(AnalyticsError):
        parse_baseline_params({"lookback": 20, "entry_z": 1.0, "exit_z": 0.2, "decision_start": -1})
