"""Numerically stable rolling statistics used by pair mean-reversion scans."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any

from moex_spread_lab.core.constants import MIN_EXPANDING_Z_HISTORY
from moex_spread_lab.core.contracts import EntryBandPoint


def expanding_population_stats(
    values: Sequence[float], eligible: Sequence[bool] | None = None
) -> list[tuple[float, float] | None]:
    """Return prior-history population statistics in one causal Welford pass."""
    result: list[tuple[float, float] | None] = [None] * len(values)
    count = 0
    mean = 0.0
    squared_deviation = 0.0
    for index, value in enumerate(values):
        if eligible is not None and not eligible[index]:
            continue
        if count >= MIN_EXPANDING_Z_HISTORY:
            result[index] = (mean, math.sqrt(squared_deviation / count))
        delta = value - mean
        count += 1
        mean += delta / count
        delta_after = value - mean
        squared_deviation += delta * delta_after
    return result


def pair_entry_band_point(
    row: Mapping[str, Any],
    history: list[float],
    index: int,
    window: int,
    entry_z: float,
    far_point_value_rub: float,
    expanding_stats: Sequence[tuple[float, float] | None] | None,
) -> EntryBandPoint:
    """Build one entry band from the prior fixed or expanding pair history."""
    if expanding_stats is not None:
        stats = expanding_stats[index]
    else:
        sample = history[-window:]
        stats = population_rolling_stats(sample) if len(sample) == window else None
    buy_level = sell_level = buy_rel = sell_rel = None
    if stats is not None and stats[1] > 0:
        width = entry_z * stats[1]
        buy_level = stats[0] - width
        sell_level = stats[0] + width
        far_value = float(row["far"]) * far_point_value_rub
        if far_value:
            buy_rel = buy_level / far_value * 100
            sell_rel = sell_level / far_value * 100
    return EntryBandPoint(
        date=str(row.get("date", "")),
        buy_level=buy_level,
        sell_level=sell_level,
        buy_level_rel=buy_rel,
        sell_level_rel=sell_rel,
    )


def population_rolling_stats(values: list[float]) -> tuple[float, float]:
    """Population mean and std with operation order matching the C fast kernel.

    Shifted two-pass summation gives exactly zero std for a constant window and
    preserves bit-for-bit parity with ``fast_compute_rolling_z``.
    """
    n = len(values)
    x0 = values[0]
    total = 0.0
    for value in values:
        total += value - x0
    mean_delta = total / n
    mean = x0 + mean_delta
    squared_delta = 0.0
    for value in values:
        shifted = (value - x0) - mean_delta
        squared_delta += shifted * shifted
    return mean, math.sqrt(squared_delta / n)


__all__ = ["population_rolling_stats"]
