"""Numerically stable rolling statistics used by pair mean-reversion scans."""

from __future__ import annotations

import math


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
