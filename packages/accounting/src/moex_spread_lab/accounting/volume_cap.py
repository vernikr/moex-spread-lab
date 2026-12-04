"""Unified reference-volume and entry volume cap for volume-constrained sizing.

The reference volume of an entry bar is the greatest of:

- the native calendar-spread volume, when a native spread instrument exists for the
  bar (``spread_volume``); and
- the smaller of the two leg volumes (``near_volume`` / ``far_volume``).

The entry volume cap is a quantity ceiling layered on top of the capital-affordability
solver: ``floor(reference_volume * cap_percent / 100)``. It can only reduce the
capital-affordable quantity, never increase it. A bar with no usable reference volume
(all volume fields absent or non-positive) is treated as volume-ineligible: the cap is
zero and the trade is skipped at sizing time.

This module is the single source of the volume definition; both the Python replay and
the C99 column builder import it so the two engines cannot diverge.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any

from moex_spread_lab.core.constants import SIZING_QUANTITY_CEILING

_PERCENT = 100.0  # magic-ok: percent-to-fraction divisor


def _pos(value: Any) -> float | None:
    """Return ``float(value)`` for a finite number > 0, else ``None``."""
    if type(value) not in (int, float) or isinstance(value, bool):
        return None
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        return None
    return number


def reference_volume(row: Mapping[str, Any]) -> float | None:
    """Reference volume of an entry bar row.

    ``max(native_spread_volume, min(near_volume, far_volume))`` with a fallback:
    when the native spread volume is absent/non-positive the leg bound alone is used;
    when every volume field is absent/non-positive the bar has no usable reference
    volume and ``None`` is returned (the bar is volume-ineligible).
    """
    native = _pos(row.get("spread_volume"))
    near = _pos(row.get("near_volume"))
    far = _pos(row.get("far_volume"))
    leg_min: float | None
    if near is not None and far is not None:
        leg_min = min(near, far)
    else:
        leg_min = near if near is not None else far
    if native is not None and leg_min is not None:
        return max(native, leg_min)
    if native is not None:
        return native
    return leg_min


def volume_cap_quantity(row: Mapping[str, Any], cap_percent: float) -> int:
    """Maximum contracts a single entry may consume on this bar under the volume cap.

    Returns ``0`` when the bar has no usable reference volume (volume-ineligible).
    A non-positive ``cap_percent`` opts out of the volume cap entirely and returns the
    sizing ceiling, leaving sizing to capital alone — but the bar must still carry a
    usable reference volume to reach this branch (handled by the ``0`` return above).
    """
    ref = reference_volume(row)
    if ref is None:
        return 0
    if cap_percent <= 0:
        return SIZING_QUANTITY_CEILING
    return max(0, math.floor(ref * cap_percent / _PERCENT))


__all__ = ["reference_volume", "volume_cap_quantity"]
