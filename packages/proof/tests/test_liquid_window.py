"""Warmup, length and hard-error rules for the liquid sub-period plan (issue #602)."""

from __future__ import annotations

import pytest

from moex_spread_lab.core.liquidity import LiquidityUnavailableError, LiquidSubPeriod
from moex_spread_lab.proof.landscape import Axis
from moex_spread_lab.proof.liquid_window import (
    minimum_observations,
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


def test_warmup_rejects_negative_delay() -> None:
    with pytest.raises(LiquidityUnavailableError):
        warmup_bars(PM_AXES, decision_delay_bars=-1)


def test_minimum_observations_follows_shortest_window() -> None:
    assert minimum_observations(PM_AXES) == 7  # lookback low 5 + 2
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
