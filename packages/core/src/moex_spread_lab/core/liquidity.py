"""Liquid sub-period selection for pair history (issue #602).

Pure functions only: no I/O, no strategy evaluation. The owner decisions of
2026-12-11 fix every formula here:

* ``r_t = min(V_A,t, V_B,t) / Q_t`` with ``Q_t = floor(C / margin_t)`` per bar
  (``C`` is ``initial_capital_rub``, ``margin_t`` the pair margin at that bar's
  closes, quantity 1). ``Q_t = 0`` means the bar fails.
* ``r_min = 100 / entry_volume_cap_percent`` (default 5.0 -> 20). This value is
  derived, never a setting. Changing the entry-volume cap therefore also moves
  the selected sub-period.
* ``kadane_log`` scores ``s_t = ln(r_t / r_min)`` with a zero pair volume floored
  at one contract, so ``s_t = ln(1 / (Q_t * r_min))`` in that case.
* ``kadane_discrete`` scores ``+1`` when ``r_t > r_min``, ``0`` when equal, and
  ``-1`` otherwise (including ``Q_t = 0`` and zero volume).
* Both variants score a bar with ``Q_t = 0`` as ``-1``. The log variant has no finite
  log value for it, and ``-inf`` would cut the Kadane segment at that bar. A ``-1``
  penalty lets the same bar be judged the same way by both variants.

The maximum-sum contiguous segment is found in one O(T) Kadane pass. Ties keep
the earliest-ending segment, and within that end the shortest start. A maximum
sum that is not strictly positive yields ``None``: the caller must report the
period as unavailable and must not fall back to the full history.
"""

from __future__ import annotations

import math
from bisect import bisect_left, bisect_right
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from .constants import LIQUIDITY_VOLUME_FLOOR_CONTRACTS, PERCENT_SCALE
from .margin import contracts_margin
from .w0 import W0Error

LIQUIDITY_VARIANTS: tuple[str, ...] = ("kadane_log", "kadane_discrete")


class LiquidityUnavailableError(W0Error):
    """The liquid sub-period cannot be built; the caller must not fall back to full history."""


@dataclass(frozen=True, slots=True)
class LiquidBar:
    """Liquidity evidence for one bar of the liquidity timeframe."""

    session_date: str
    reference_position: int
    ratio: float | None
    score: float


@dataclass(frozen=True, slots=True)
class LiquidSubPeriod:
    """Inclusive ``[first, last]`` window over the liquidity-timeframe rows."""

    variant: str
    first_index: int
    last_index: int
    first_session: str
    last_session: str
    score: float


def liquidity_threshold(entry_volume_cap_percent: float) -> float:
    """``r_min = 100 / entry_volume_cap_percent``; the cap must be a positive finite percent."""
    cap = float(entry_volume_cap_percent)
    if not math.isfinite(cap) or cap <= 0:
        raise LiquidityUnavailableError("entry_volume_cap_percent must be positive and finite")
    return PERCENT_SCALE / cap


def reference_position(initial_capital_rub: float, margin: float) -> int:
    """``Q_t = floor(C / margin_t)``; zero when the margin is unusable."""
    if not math.isfinite(margin) or margin <= 0:
        return 0
    return max(0, math.floor(initial_capital_rub / margin))


def _volume(value: Any) -> float:
    """Non-numeric, non-finite or negative volume counts as no volume (floored later)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    number = float(value)
    return number if math.isfinite(number) and number > 0 else 0.0


def pair_volume(near_volume: Any, far_volume: Any) -> float:
    """``min(V_A, V_B)`` for one bar: the leg-limited pair volume."""
    return min(_volume(near_volume), _volume(far_volume))


def liquidity_score(
    volume: float,
    position: int,
    *,
    entry_volume_cap_percent: float,
    variant: str,
) -> float:
    """Per-bar Kadane score for the chosen variant (see module docstring)."""
    if variant not in LIQUIDITY_VARIANTS:
        raise LiquidityUnavailableError(f"unknown liquidity variant: {variant!r}")
    if position <= 0:
        return -1.0
    if variant == "kadane_discrete":
        # Exact comparison of V / Q with 100 / cap, so r_t == r_min is detected without
        # float rounding: V * cap == 100 * Q.
        lhs = Decimal(str(volume)) * Decimal(str(entry_volume_cap_percent))
        rhs = Decimal(str(PERCENT_SCALE)) * Decimal(position)
        if lhs == rhs:
            return 0.0
        return 1.0 if lhs > rhs else -1.0
    floored = max(volume, float(LIQUIDITY_VOLUME_FLOOR_CONTRACTS))
    return math.log(floored / position) - math.log(liquidity_threshold(entry_volume_cap_percent))


def max_sum_segment(scores: Sequence[float]) -> tuple[int, int, float] | None:
    """Kadane's maximum-sum contiguous segment ``(first, last, sum)``; ``None`` if not > 0.

    Deterministic: strict improvement keeps the earliest-ending maximum, and a
    non-positive running sum restarts the segment, so the shortest start wins ties.
    """
    best_sum = -math.inf
    best_first = best_last = -1
    running = 0.0
    start = 0
    for index, score in enumerate(scores):
        if index == 0 or running <= 0:
            running = score
            start = index
        else:
            running += score
        if running > best_sum:
            best_sum = running
            best_first, best_last = start, index
    if best_first < 0 or not best_sum > 0:
        return None
    return best_first, best_last, best_sum


def spread_volume(value: Any) -> float:
    """Native calendar-spread volume for one bar; missing or invalid counts as zero."""
    return _volume(value)


def scored_bars(
    items: Sequence[tuple[str, float, float]],
    *,
    initial_capital_rub: float,
    entry_volume_cap_percent: float,
    variant: str,
) -> list[LiquidBar]:
    """Score ``(session_date, volume, margin)`` items; the one formula for pairs and spreads.

    ``volume`` is the reference volume of one bar (the thin leg for a pair, the spread
    itself for a calendar trade) and ``margin`` the margin of one trade at that bar.
    Items must be chronological.
    """
    bars: list[LiquidBar] = []
    for session_date, volume, margin in items:
        position = reference_position(initial_capital_rub, margin)
        ratio = volume / position if position > 0 else None
        score = liquidity_score(
            volume,
            position,
            entry_volume_cap_percent=entry_volume_cap_percent,
            variant=variant,
        )
        bars.append(
            LiquidBar(
                session_date=str(session_date),
                reference_position=position,
                ratio=ratio,
                score=score,
            )
        )
    return bars


def liquidity_bars(
    rows: Sequence[Mapping[str, Any]],
    *,
    near_contract: Mapping[str, Any],
    far_contract: Mapping[str, Any],
    initial_capital_rub: float,
    entry_volume_cap_percent: float,
    variant: str,
) -> list[LiquidBar]:
    """Score every normalized pair row of one liquidity timeframe.

    Each row needs ``session_date``, ``near_close``, ``far_close``, ``near_volume``
    and ``far_volume``. The reference volume is the thin leg, ``min(V_A, V_B)``.
    """
    items: list[tuple[str, float, float]] = []
    for row in rows:
        margin = contracts_margin(near_contract, far_contract, row["near_close"], row["far_close"])
        volume = pair_volume(row.get("near_volume"), row.get("far_volume"))
        items.append((str(row["session_date"]), volume, margin))
    return scored_bars(
        items,
        initial_capital_rub=initial_capital_rub,
        entry_volume_cap_percent=entry_volume_cap_percent,
        variant=variant,
    )


def spread_liquidity_bars(
    rows: Sequence[Mapping[str, Any]],
    *,
    initial_capital_rub: float,
    entry_volume_cap_percent: float,
    variant: str,
) -> list[LiquidBar]:
    """Score every calendar-spread row: the reference volume is the spread's own volume.

    Each row needs ``session_date``, ``spread_volume`` and ``margin`` (the catalog margin
    of one trade). Only native spread volume is accepted; callers must reject windows
    without it before scoring.
    """
    items = [
        (str(row["session_date"]), spread_volume(row.get("spread_volume")), _margin(row))
        for row in rows
    ]
    return scored_bars(
        items,
        initial_capital_rub=initial_capital_rub,
        entry_volume_cap_percent=entry_volume_cap_percent,
        variant=variant,
    )


def _margin(row: Mapping[str, Any]) -> float:
    """Catalog margin of one trade; non-numeric or non-finite counts as unusable (Q_t = 0)."""
    value = row.get("margin")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    number = float(value)
    return number if math.isfinite(number) else 0.0


def liquid_sub_period(
    bars: Sequence[LiquidBar],
    *,
    variant: str,
) -> LiquidSubPeriod:
    """Kadane over the scored liquidity timeframe; raises when no positive segment exists."""
    if not bars:
        raise LiquidityUnavailableError("liquidity timeframe has no bars for this pair")
    segment = max_sum_segment([bar.score for bar in bars])
    if segment is None:
        raise LiquidityUnavailableError(
            f"no liquid sub-period: maximum {variant} sum is not positive"
        )
    first, last, total = segment
    return LiquidSubPeriod(
        variant=variant,
        first_index=first,
        last_index=last,
        first_session=bars[first].session_date,
        last_session=bars[last].session_date,
        score=total,
    )


def session_indices(
    session_dates: Sequence[str],
    period: LiquidSubPeriod,
) -> tuple[int, int]:
    """Map ``[L, R]`` to an inclusive index range over bars sorted by session date.

    Bars whose session date lies between the period's first and last session dates
    (both inclusive) are kept, regardless of the bar's own timeframe. The result
    must be non-empty, otherwise the period is unavailable on this timeframe.
    """
    first = bisect_left(session_dates, period.first_session)
    last = bisect_right(session_dates, period.last_session) - 1
    if first > last:
        raise LiquidityUnavailableError(
            f"liquid sub-period {period.first_session}..{period.last_session} "
            "has no bars on the search timeframe"
        )
    return first, last


__all__ = [
    "LIQUIDITY_VARIANTS",
    "LiquidBar",
    "LiquidSubPeriod",
    "LiquidityUnavailableError",
    "liquid_sub_period",
    "liquidity_bars",
    "liquidity_score",
    "liquidity_threshold",
    "max_sum_segment",
    "pair_volume",
    "reference_position",
    "scored_bars",
    "session_indices",
    "spread_liquidity_bars",
    "spread_volume",
]
