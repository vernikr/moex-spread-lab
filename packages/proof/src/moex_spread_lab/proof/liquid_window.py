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

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, cast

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

    @property
    def observations(self) -> int:
        return self.last_index - self.first_index + 1


def warmup_bars(axes: Mapping[str, Axis], decision_delay_bars: int) -> int:
    """Bars needed before ``L``: the longest window in the grid plus the decision delay.

    Derived from the strategy's own parameter range (its upper bound is the longest
    window the search can ask for), never a fixed number.
    """
    if decision_delay_bars < 0:
        raise LiquidityUnavailableError("decision delay must be non-negative")
    longest = max((int(axes[name].high) for name in WINDOW_AXES if name in axes), default=0)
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
    return LiquidWindowPlan(
        period=period,
        warmup_start=first - warmup,
        first_index=first,
        last_index=last,
        warmup=warmup,
    )


def plan_from_rows(
    rows: Sequence[Mapping[str, Any]],
    near_contract: Mapping[str, Any],
    far_contract: Mapping[str, Any],
    settings: ResearchSettings,
    axes: Mapping[str, Axis],
    simulation_timeframe: str,
    decision_delay_bars: int,
) -> LiquidWindowPlan:
    """Full pipeline on the simulation rows: score, Kadane, then warmup and length checks.

    Only ``liquidity_timeframe`` equal to the simulation timeframe (or ``global``) is
    implemented. Any other choice fails closed: no silent substitution.
    """
    if settings.liquidity_timeframe not in ("global", simulation_timeframe):
        raise LiquidityUnavailableError(
            f"liquidity timeframe {settings.liquidity_timeframe} differs from the simulation "
            f"timeframe {simulation_timeframe}; cross-timeframe liquidity is not available yet"
        )
    if not rows:
        raise LiquidityUnavailableError("no complete pair bars to build the liquid sub-period")
    bars = liquidity_bars(
        rows,
        near_contract=near_contract,
        far_contract=far_contract,
        initial_capital_rub=settings.initial_capital_rub,
        entry_volume_cap_percent=settings.entry_volume_cap_percent,
        variant=settings.liquidity_period,
    )
    period = liquid_sub_period(bars, variant=settings.liquidity_period)
    return plan_liquid_window(
        [str(row["session_date"]) for row in rows],
        period,
        warmup=warmup_bars(axes, decision_delay_bars),
        minimum=minimum_observations(axes),
    )


def member_provenance(report: Mapping[str, Any]) -> dict[str, Any]:
    """Per-member liquid `[L,R]` for a cohort row; empty for full history so it stays unchanged."""
    window = cast(Mapping[str, Any], report.get("provenance") or {}).get("liquid_window")
    return {} if window is None else {"liquid_window": window}


__all__ = [
    "LiquidWindowPlan",
    "member_provenance",
    "minimum_observations",
    "plan_from_rows",
    "plan_liquid_window",
    "warmup_bars",
]
