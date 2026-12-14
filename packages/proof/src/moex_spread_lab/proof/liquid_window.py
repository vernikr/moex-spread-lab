"""Planning for the liquid sub-period ``[L, R]`` used by search and replay (issue #602).

Pure index arithmetic over the simulation rows. It decides where the account may
start (``L``), how many complete bars must exist before ``L`` so that indicators
have a value at ``L`` (warmup), and whether the window is long enough for the
search. Every failure is a hard error that names the required minimum; nothing
widens the window or falls back to the full history.

Warmup bars feed indicators only. Trades, the account, metrics, LQDT marks and
funding evidence start at ``L``; that is enforced by the replay, not here.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any, cast

from moex_spread_lab.core.constants import MIN_EXPANDING_Z_HISTORY
from moex_spread_lab.core.liquidity import (
    LiquidityUnavailableError,
    LiquidSubPeriod,
    liquid_sub_period,
    liquidity_bars,
    session_indices,
)
from moex_spread_lab.core.settings import ResearchSettings

from .landscape import Axis

WINDOW_AXES: tuple[str, ...] = ("lookback", "window")


@dataclass(frozen=True, slots=True)
class LiquidWindowPlan:
    """Row indices over the simulation series; ``last_index`` is inclusive."""

    period: LiquidSubPeriod
    warmup_start: int
    first_index: int
    last_index: int
    warmup: int
    liquidity_timeframe: str = "global"
    # Same timeframe as the simulation: bar bounds are exact and `first_key`/`last_key`
    # are the simulation row dates of L and R. Otherwise `[L,R]` maps by session date.
    exact: bool = False
    first_key: str = ""
    last_key: str = ""
    # Canonical hash of the liquidity evidence (date, r_t, reference position per bar).
    r_t_sha256: str = ""

    @property
    def observations(self) -> int:
        return self.last_index - self.first_index + 1


def row_key(row: Mapping[str, Any], exact: bool) -> str:
    """Comparable key of a simulation row: the bar timestamp when `exact`, else its session date."""
    return str(row["date"]) if exact else str(row.get("session_date", str(row["date"])[:10]))


def starts_at_L(row: Mapping[str, Any], plan: LiquidWindowPlan) -> bool:
    """True when the row is inside `[L, ...)` at the plan's granularity."""
    start = plan.first_key if plan.exact else plan.period.first_session
    return row_key(row, plan.exact) >= str(start)


def bars_digest(rows: Sequence[Mapping[str, Any]], bars: Sequence[Any]) -> str:
    """Canonical SHA-256 of the liquidity evidence: date, r_t and reference position per bar."""
    payload = [
        [
            str(row["date"]),
            None if bar.ratio is None else round(float(bar.ratio), 12),
            int(bar.reference_position),
        ]
        for row, bar in zip(rows, bars, strict=True)
    ]
    return hashlib.sha256(
        json.dumps(payload, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()


def warmup_bars(axes: Mapping[str, Axis], decision_delay_bars: int) -> int:
    """Bars needed before ``L``: the search maximum plus delay, with expanding warm-up.

    A zero lower bound permits an expanding estimator, which needs two prior eligible
    observations even when the search maximum is also zero. The remaining warm-up is
    derived from the strategy's longest fixed window, never a fixed legacy number.
    """
    if decision_delay_bars < 0:
        raise LiquidityUnavailableError("decision delay must be non-negative")
    has_expanding = any(name in axes and axes[name].low == 0 for name in WINDOW_AXES)
    longest = max((int(axes[name].high) for name in WINDOW_AXES if name in axes), default=0)
    if has_expanding:
        longest = max(longest, MIN_EXPANDING_Z_HISTORY)
    return longest + decision_delay_bars


def minimum_observations(axes: Mapping[str, Axis]) -> int:
    """Smallest ``[L, R]`` length the search accepts: the shortest window plus two.

    Matches the admission rule already used for training (``_filter_training``).
    """
    return max((int(axes[name].low) + 2 for name in WINDOW_AXES if name in axes), default=2)


def plan_liquid_window(
    session_dates: Sequence[str],
    period: LiquidSubPeriod,
    *,
    warmup: int,
    minimum: int,
) -> LiquidWindowPlan:
    """Map ``[L, R]`` onto the simulation rows and enforce the warmup and length rules.

    ``session_dates`` must be the simulation rows' session dates in ascending order.
    Raises ``LiquidityUnavailableError`` with the required minimum when there are not
    enough complete bars before ``L`` or not enough bars inside ``[L, R]``.
    """
    first, last = session_indices(session_dates, period)
    _check_window(first, last, period, warmup=warmup, minimum=minimum)
    return LiquidWindowPlan(
        period=period,
        warmup_start=first - warmup,
        first_index=first,
        last_index=last,
        warmup=warmup,
    )


def plan_exact_window(
    rows: Sequence[Mapping[str, Any]],
    period: LiquidSubPeriod,
    *,
    warmup: int,
    minimum: int,
) -> LiquidWindowPlan:
    """Same-timeframe window: the liquidity bars are the simulation rows, so bounds stay exact."""
    first, last = period.first_index, period.last_index
    if not 0 <= first <= last < len(rows):
        raise LiquidityUnavailableError(
            f"liquid sub-period {period.first_session}..{period.last_session} points outside the bars"
        )
    _check_window(first, last, period, warmup=warmup, minimum=minimum)
    return LiquidWindowPlan(
        period=period,
        warmup_start=first - warmup,
        first_index=first,
        last_index=last,
        warmup=warmup,
        exact=True,
        first_key=str(rows[first]["date"]),
        last_key=str(rows[last]["date"]),
    )


def _check_window(
    first: int, last: int, period: LiquidSubPeriod, *, warmup: int, minimum: int
) -> None:
    if first < warmup:
        raise LiquidityUnavailableError(
            f"liquid sub-period starts {period.first_session}: {first} complete bars exist "
            f"before it, but indicators need {warmup}. Select a later period or a shorter "
            "window grid."
        )
    observed = last - first + 1
    if observed < minimum:
        raise LiquidityUnavailableError(
            f"liquid sub-period {period.first_session}..{period.last_session} has {observed} "
            f"bars; the search needs at least {minimum}."
        )


def plan_from_series(
    series: Mapping[str, Any],
    liquidity_series: Mapping[str, Any] | None,
    near: str,
    far: str,
    settings: ResearchSettings,
    axes: Mapping[str, Axis],
    decision_delay_bars: int,
) -> LiquidWindowPlan:
    """Score, Kadane, map to the simulation rows, then check warmup and length.

    ``series`` is the normalized simulation series (``rows``, ``timeframe``,
    ``contracts``). ``liquidity_series`` is the same shape at the liquidity timeframe
    when ``settings.liquidity_timeframe`` names another one; it is ``None`` otherwise.
    The period is found on the liquidity rows and mapped to the simulation rows by
    session date, inclusive at both ends, so the two timeframes may differ in either
    direction. Missing liquidity data is a hard error, never a fallback to ``global``.
    """
    simulation_timeframe = str(series["timeframe"])
    requested = settings.liquidity_timeframe
    if requested in ("global", simulation_timeframe):
        source, timeframe = series, simulation_timeframe
    elif liquidity_series is None:
        raise LiquidityUnavailableError(
            f"liquidity timeframe {requested} has no data for this pair; no fallback is used"
        )
    else:
        source, timeframe = liquidity_series, requested
    rows = series["rows"]
    if not rows:
        raise LiquidityUnavailableError("no complete pair bars to build the liquid sub-period")
    if not source["rows"]:
        raise LiquidityUnavailableError(f"liquidity timeframe {timeframe} has no complete bars")
    bars = liquidity_bars(
        source["rows"],
        near_contract=source["contracts"][near],
        far_contract=source["contracts"][far],
        initial_capital_rub=settings.initial_capital_rub,
        entry_volume_cap_percent=settings.entry_volume_cap_percent,
        variant=settings.liquidity_period,
    )
    period = liquid_sub_period(bars, variant=settings.liquidity_period)
    warmup = warmup_bars(axes, decision_delay_bars)
    minimum = minimum_observations(axes)
    digest = bars_digest(source["rows"], bars)
    if source is series:
        plan = plan_exact_window(rows, period, warmup=warmup, minimum=minimum)
    else:
        plan = plan_liquid_window(
            [str(row["session_date"]) for row in rows], period, warmup=warmup, minimum=minimum
        )
    return replace(plan, liquidity_timeframe=timeframe, r_t_sha256=digest)


def member_provenance(report: Mapping[str, Any]) -> dict[str, Any]:
    """Per-member liquid `[L,R]` for a cohort row; empty for full history so it stays unchanged."""
    window = cast(Mapping[str, Any], report.get("provenance") or {}).get("liquid_window")
    return {} if window is None else {"liquid_window": window}


__all__ = [
    "LiquidWindowPlan",
    "member_provenance",
    "minimum_observations",
    "plan_from_series",
    "plan_liquid_window",
    "warmup_bars",
]


def calendar_liquidity_request(
    settings: ResearchSettings, selection: Mapping[str, Any]
) -> dict[str, Any] | None:
    """Liquidity request for a calendar replay; ``None`` keeps the full history.

    Calendar windows score their own native spread volume against the catalog margin
    (the same formula as pairs). The liquidity timeframe must be ``global`` or the
    window's own timeframe; a different one is refused rather than substituted.
    """
    if settings.liquidity_period == "full":
        return None
    if settings.liquidity_timeframe not in ("global", settings.timeframe):
        raise LiquidityUnavailableError(
            "calendar windows score liquidity on their own timeframe; "
            "set the liquidity timeframe to 'global'"
        )
    from .strategy_catalog import get_strategy_axes, get_strategy_registry

    strategy = str(selection.get("strategy", ""))
    try:
        axes = get_strategy_axes(get_strategy_registry())[strategy]
    except KeyError as exc:
        raise LiquidityUnavailableError(
            f"no search axes for strategy {strategy!r}; the liquid sub-period is unavailable"
        ) from exc
    return {
        "variant": settings.liquidity_period,
        "entry_volume_cap_percent": settings.entry_volume_cap_percent,
        "initial_capital": settings.initial_capital_rub,
        "warmup_bars": warmup_bars(axes, 1),
        "timeframe": settings.liquidity_timeframe,
    }
