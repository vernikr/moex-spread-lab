"""Exact `[L, R]` bounds on a same-timeframe intraday series (issue #602).

Session-date matching is correct only across timeframes. On the search timeframe the
bars carry their own timestamps, so `L` and `R` must cut at those bars, not at the
whole session. The fixture is hourly; no real candles are needed.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from moex_spread_lab.core.liquidity import LiquidBar, LiquidityUnavailableError, LiquidSubPeriod
from moex_spread_lab.proof.liquid_window import (
    LiquidWindowPlan,
    bars_digest,
    plan_exact_window,
    plan_liquid_window,
    row_key,
    starts_at_L,
)
from moex_spread_lab.proof.market_window import _inside_cutoff, effective_through


def _hourly_rows(
    days: list[str], hours: tuple[int, ...] = (10, 11, 12, 13)
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for day in days:
        for hour in hours:
            ts = f"{day}T{hour:02d}:00:00"
            rows.append({"date": ts, "session_date": day, "timestamp": ts})
    return rows


DAYS = ["2025-07-01", "2025-07-02", "2025-07-03", "2025-07-04"]


def _exact_plan(rows: list[dict[str, Any]], first: int, last: int) -> LiquidWindowPlan:
    period = LiquidSubPeriod(
        variant="full",
        first_index=first,
        last_index=last,
        first_session=rows[first]["session_date"],
        last_session=rows[last]["session_date"],
        score=1.0,
    )
    return plan_exact_window(rows, period, warmup=0, minimum=1)


def _kept(rows: list[dict[str, Any]], plan: LiquidWindowPlan) -> list[str]:
    """Rows that the replay keeps: `[L, cutoff]`, cut exactly as `_base_window` does."""
    through = effective_through(SimpleNamespace(liquid=plan, through=None))
    intraday = True
    kept = [row for row in rows if starts_at_L(row, plan)]
    if through is not None:
        kept = [row for row in kept if _inside_cutoff(row, through, intraday)]
    return [row["date"] for row in kept]


def test_hourly_window_starts_and_ends_on_the_exact_bar() -> None:
    rows = _hourly_rows(DAYS)
    # L = 2025-07-02 11:00, R = 2025-07-03 12:00 (indexes 5 and 10)
    plan = _exact_plan(rows, first=5, last=10)

    kept = _kept(rows, plan)

    assert kept[0] == "2025-07-02T11:00:00", "must not start at the session's first hour"
    assert kept[-1] == "2025-07-03T12:00:00", "must not run to the end of R's session"
    assert "2025-07-02T10:00:00" not in kept
    assert "2025-07-03T13:00:00" not in kept
    assert len(kept) == 6


def test_date_only_through_caps_at_R_bar_when_it_reaches_R_session() -> None:
    rows = _hourly_rows(DAYS)
    plan = _exact_plan(rows, first=5, last=10)

    assert effective_through(SimpleNamespace(liquid=plan, through="2025-07-03")) == (
        "2025-07-03T12:00:00"
    )
    assert effective_through(SimpleNamespace(liquid=plan, through="2025-07-04")) == (
        "2025-07-03T12:00:00"
    )


def test_date_only_through_before_R_session_keeps_whole_day_semantics() -> None:
    rows = _hourly_rows(DAYS)
    plan = _exact_plan(rows, first=5, last=10)

    assert effective_through(SimpleNamespace(liquid=plan, through="2025-07-02")) == "2025-07-02"


def test_cross_timeframe_plan_keeps_session_semantics() -> None:
    """Liquidity on another timeframe maps `[L, R]` by session date, inclusive."""
    sessions = [day for day in DAYS for _ in range(2)]
    period = LiquidSubPeriod(
        variant="full",
        first_index=0,
        last_index=1,
        first_session="2025-07-02",
        last_session="2025-07-03",
        score=1.0,
    )
    plan = plan_liquid_window(sessions, period, warmup=0, minimum=1)

    assert plan.exact is False
    assert (plan.first_index, plan.last_index) == (2, 5)
    assert effective_through(SimpleNamespace(liquid=plan, through=None)) == "2025-07-03"


def test_exact_plan_checks_warmup_and_minimum() -> None:
    rows = _hourly_rows(DAYS)
    period = LiquidSubPeriod("full", 2, 9, "2025-07-01", "2025-07-03", 1.0)
    with pytest.raises(LiquidityUnavailableError, match="indicators need 5"):
        plan_exact_window(rows, period, warmup=5, minimum=1)
    with pytest.raises(LiquidityUnavailableError, match="at least 20"):
        plan_exact_window(rows, period, warmup=0, minimum=20)


def test_timestamp_through_inside_R_session_is_not_widened() -> None:
    """Training ends inside R's session: the cut stays at the timestamp, not the day."""
    rows = _hourly_rows(DAYS)
    plan = _exact_plan(rows, first=5, last=10)

    assert effective_through(SimpleNamespace(liquid=plan, through="2025-07-03T11:00:00")) == (
        "2025-07-03T11:00:00"
    )
    kept = [
        row["date"]
        for row in rows
        if starts_at_L(row, plan) and _inside_cutoff(row, "2025-07-03T11:00:00", True)
    ]
    assert kept[-1] == "2025-07-03T11:00:00"


def test_timestamp_through_on_cross_timeframe_plan_is_not_widened() -> None:
    sessions = [day for day in DAYS for _ in range(2)]
    period = LiquidSubPeriod("full", 0, 1, "2025-07-02", "2025-07-03", 1.0)
    plan = plan_liquid_window(sessions, period, warmup=0, minimum=1)

    assert effective_through(SimpleNamespace(liquid=plan, through="2025-07-03T11:00:00")) == (
        "2025-07-03T11:00:00"
    )
    assert effective_through(SimpleNamespace(liquid=plan, through="2025-07-04T09:00:00")) == (
        "2025-07-03"
    )


def test_row_key_follows_granularity() -> None:
    row = {"date": "2025-07-02T11:00:00", "session_date": "2025-07-02"}
    assert row_key(row, exact=True) == "2025-07-02T11:00:00"
    assert row_key(row, exact=False) == "2025-07-02"


def _bar(day: str, ratio: float | None, position: int) -> LiquidBar:
    return LiquidBar(session_date=day, reference_position=position, ratio=ratio, score=0.0)


def test_r_t_digest_is_deterministic_and_sensitive_to_each_bar() -> None:
    rows = _hourly_rows(DAYS[:1], hours=(10, 11))
    bars = [_bar("2025-07-01", 1.5, 3), _bar("2025-07-01", 2.0, 4)]
    base = bars_digest(rows, bars)

    assert base == bars_digest(rows, list(bars))
    assert base != bars_digest(rows, [_bar("2025-07-01", 1.6, 3), bars[1]])
    assert base != bars_digest(rows, [bars[0], _bar("2025-07-01", 2.0, 5)])
    assert base != bars_digest(rows, [bars[0], _bar("2025-07-01", None, 4)])
