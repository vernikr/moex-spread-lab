"""Warmup, length and hard-error rules for the liquid sub-period plan (issue #602)."""

from __future__ import annotations

import pytest

from moex_spread_lab.core.liquidity import LiquidityUnavailableError, LiquidSubPeriod
from moex_spread_lab.core.settings import ResearchSettings
from moex_spread_lab.proof.landscape import Axis
from moex_spread_lab.proof.liquid_window import (
    minimum_observations,
    plan_from_series,
    plan_liquid_window,
    warmup_bars,
)

PM_AXES = {
    "lookback": Axis(5, 80, 1, kind="int"),
    "entry_z": Axis(0.5, 5.0, 0.1),
    "exit_z": Axis(0.0, 2.0, 0.1),
}


def _dates(count: int) -> list[str]:
    # Consecutive synthetic session dates: index i -> day i of an unbounded calendar.
    return [f"d{index:04d}" for index in range(count)]


def _period(first: str, last: str) -> LiquidSubPeriod:
    return LiquidSubPeriod(
        variant="kadane_discrete",
        first_index=0,
        last_index=0,
        first_session=first,
        last_session=last,
        score=1.0,
    )


def test_warmup_is_longest_window_in_grid_plus_delay_not_a_constant() -> None:
    assert warmup_bars(PM_AXES, decision_delay_bars=0) == 80
    assert warmup_bars(PM_AXES, decision_delay_bars=1) == 81
    calendar_axes = {"window": Axis(3, 60, 1, kind="int")}
    assert warmup_bars(calendar_axes, decision_delay_bars=0) == 60
    assert warmup_bars({"entry_z": Axis(0.5, 5.0, 0.1)}, decision_delay_bars=0) == 0
    expanding_only = {"lookback": Axis(0, 0, 1, kind="int")}
    assert warmup_bars(expanding_only, decision_delay_bars=0) == 2
    assert warmup_bars(expanding_only, decision_delay_bars=1) == 3
    assert warmup_bars({"lookback": Axis(0, 80, 1, kind="int")}, 1) == 81


def test_warmup_rejects_negative_delay() -> None:
    with pytest.raises(LiquidityUnavailableError):
        warmup_bars(PM_AXES, decision_delay_bars=-1)


def test_minimum_observations_follows_shortest_window() -> None:
    assert minimum_observations(PM_AXES) == 7  # lookback low 5 + 2
    assert minimum_observations({"lookback": Axis(0, 0, 1, kind="int")}) == 2
    assert minimum_observations({"entry_z": Axis(0.5, 5.0, 0.1)}) == 2


def test_plan_places_warmup_before_l_and_inclusive_r() -> None:
    dates = _dates(300)
    period = _period(dates[100], dates[199])
    plan = plan_liquid_window(dates, period, warmup=80, minimum=7)
    assert plan.first_index == 100
    assert plan.last_index == 199
    assert plan.warmup_start == 20  # 80 bars of warmup before L
    assert plan.observations == 100


def test_exactly_enough_warmup_is_accepted_and_one_less_is_a_hard_error() -> None:
    dates = _dates(200)
    ok = plan_liquid_window(dates, _period(dates[80], dates[150]), warmup=80, minimum=7)
    assert ok.warmup_start == 0
    with pytest.raises(LiquidityUnavailableError, match="79 complete bars"):
        plan_liquid_window(dates, _period(dates[79], dates[150]), warmup=80, minimum=7)


def test_missing_warmup_at_start_of_history_is_a_hard_error_with_required_count() -> None:
    dates = _dates(200)
    with pytest.raises(LiquidityUnavailableError) as err:
        plan_liquid_window(dates, _period(dates[10], dates[150]), warmup=80, minimum=7)
    message = str(err.value)
    assert "10 complete bars" in message
    assert "indicators need 80" in message


def test_window_shorter_than_minimum_is_a_hard_error_with_required_minimum() -> None:
    dates = _dates(300)
    with pytest.raises(LiquidityUnavailableError) as err:
        plan_liquid_window(dates, _period(dates[100], dates[105]), warmup=80, minimum=7)
    assert "has 6 bars" in str(err.value)
    assert "at least 7" in str(err.value)


def test_single_bar_period_never_becomes_a_degenerate_simulation() -> None:
    dates = _dates(300)
    with pytest.raises(LiquidityUnavailableError, match="at least 7"):
        plan_liquid_window(dates, _period(dates[120], dates[120]), warmup=80, minimum=7)


def test_period_outside_the_series_is_unavailable_not_widened() -> None:
    dates = _dates(300)
    with pytest.raises(LiquidityUnavailableError, match="no bars"):
        plan_liquid_window(dates, _period("z9999", "z9999"), warmup=0, minimum=2)


def test_intraday_rows_count_bars_not_sessions_for_warmup() -> None:
    # Hourly-like rows: three bars per session. Warmup counts bars, not sessions.
    sessions = [f"2026-01-{day:02d}" for day in range(1, 8) for _ in range(3)]
    period = _period("2026-01-04", "2026-01-06")
    plan = plan_liquid_window(sessions, period, warmup=9, minimum=7)
    assert plan.first_index == 9
    assert plan.last_index == 17
    # 2026-01-03 starts after only two sessions (six bars), short of the nine required.
    with pytest.raises(LiquidityUnavailableError, match="6 complete bars"):
        plan_liquid_window(sessions, _period("2026-01-03", "2026-01-06"), warmup=9, minimum=7)


# --- Cross-timeframe liquidity (issue #602): r_t on one timeframe, the window on another. ---

UNIT_CONTRACT = {"tick_value": 1.0, "tick_size": 1.0}
LIQUID_VOLUME = 90_000  # margin 10 at price 100 -> Q = 3000; 90 000 / 3000 = 30 > r_min 20
ILLIQUID_VOLUME = 1
CROSS_AXES = {"lookback": Axis(2, 5, 1, kind="int")}  # warmup 5 bars, minimum 4 bars


def _bar(stamp: str, volume: int) -> dict[str, object]:
    # Normalized rows carry the date only in session_date; intraday stamps live in "date".
    return {
        "date": stamp,
        "session_date": stamp[:10],
        "near_close": 100.0,
        "far_close": 100.0,
        "near_volume": volume,
        "far_volume": volume,
    }


def _series(timeframe: str, rows: list[dict[str, object]]) -> dict[str, object]:
    return {
        "timeframe": timeframe,
        "rows": rows,
        "contracts": {"A": UNIT_CONTRACT, "B": UNIT_CONTRACT},
    }


def _settings(liquidity_timeframe: str) -> ResearchSettings:
    return ResearchSettings(
        liquidity_period="kadane_discrete",
        liquidity_timeframe=liquidity_timeframe,
        initial_capital_rub=30_000.0,
        entry_volume_cap_percent=5.0,
    )


def _daily_sessions(count: int) -> list[str]:
    return [f"2026-02-{day:02d}" for day in range(1, count + 1)]


def _hourly_bars(days: int) -> list[str]:
    return [f"{day}T{hour:02d}" for day in _daily_sessions(days) for hour in (9, 10, 11)]


def test_hourly_liquidity_maps_onto_daily_simulation_by_session_date() -> None:
    sessions = _daily_sessions(20)
    sim = _series("1d", [_bar(day, LIQUID_VOLUME) for day in sessions])
    # Liquid on the 11th-14th only, and only from 09:00 on the 11th to 11:00 on the 14th.
    hourly = []
    for stamp in _hourly_bars(20):
        day = stamp.split("T")[0]
        liquid = "2026-02-11" <= day <= "2026-02-14"
        hourly.append(_bar(stamp, LIQUID_VOLUME if liquid else ILLIQUID_VOLUME))
    plan = plan_from_series(
        sim, _series("1h", hourly), "A", "B", _settings("1h"), CROSS_AXES, decision_delay_bars=0
    )
    assert plan.liquidity_timeframe == "1h"
    assert (plan.period.first_session, plan.period.last_session) == ("2026-02-11", "2026-02-14")
    # Mapped by date, inclusive at both ends: the whole 11th through the 14th of the daily rows.
    assert (plan.first_index, plan.last_index) == (10, 13)
    assert plan.warmup == 5 and plan.warmup_start == 5


def test_daily_liquidity_maps_onto_hourly_simulation_by_session_date() -> None:
    days = _daily_sessions(20)
    sim = _series("1h", [_bar(stamp, LIQUID_VOLUME) for stamp in _hourly_bars(20)])
    daily = [
        _bar(day, LIQUID_VOLUME if "2026-02-11" <= day <= "2026-02-14" else ILLIQUID_VOLUME)
        for day in days
    ]
    plan = plan_from_series(
        sim, _series("1d", daily), "A", "B", _settings("1d"), CROSS_AXES, decision_delay_bars=0
    )
    assert plan.liquidity_timeframe == "1d"
    # Every intraday bar of the 11th through the 14th is kept: bars 30..41 of the 60.
    assert (plan.first_index, plan.last_index) == (30, 41)


def test_missing_liquidity_timeframe_series_is_unavailable_not_global() -> None:
    sim = _series("1d", [_bar(day, LIQUID_VOLUME) for day in _daily_sessions(20)])
    with pytest.raises(LiquidityUnavailableError, match="no fallback"):
        plan_from_series(sim, None, "A", "B", _settings("1h"), CROSS_AXES, decision_delay_bars=0)


def test_global_liquidity_keeps_the_simulation_timeframe_in_provenance() -> None:
    # Days 1-5 are illiquid so that the liquid period starts after the 5-bar warmup.
    sim = _series(
        "1d",
        [
            _bar(day, ILLIQUID_VOLUME if index < 5 else LIQUID_VOLUME)
            for index, day in enumerate(_daily_sessions(20))
        ],
    )
    plan = plan_from_series(
        sim, None, "A", "B", _settings("global"), CROSS_AXES, decision_delay_bars=0
    )
    assert plan.liquidity_timeframe == "1d"
