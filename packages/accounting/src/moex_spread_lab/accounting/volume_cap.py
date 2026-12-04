"""Canonical entry-bar volume and exact per-entry participation cap."""

from __future__ import annotations

import math
from collections.abc import Mapping
from decimal import ROUND_FLOOR, Decimal
from numbers import Real
from typing import Any, Literal

from moex_spread_lab.core.constants import SIZING_QUANTITY_CEILING

type VolumeSource = Literal["native", "legs"]


def _positive(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, Real):
        return None
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        return None
    return number


def reference_volume_and_source(
    row: Mapping[str, Any],
) -> tuple[float | None, VolumeSource | None]:
    """Return ``max(native, min(near, far))`` and the binding source.

    A synthetic leg bound exists only when both legs have positive observed
    volume. A positive native-spread observation remains usable on its own.
    """
    native = _positive(row.get("spread_volume"))
    near = _positive(row.get("near_volume"))
    far = _positive(row.get("far_volume"))
    legs = min(near, far) if near is not None and far is not None else None
    if native is None:
        return (legs, "legs") if legs is not None else (None, None)
    if legs is None or native >= legs:
        return native, "native"
    return legs, "legs"


def reference_volume(row: Mapping[str, Any]) -> float | None:
    """Reference volume of the fill bar, or ``None`` when it is unavailable."""
    return reference_volume_and_source(row)[0]


def volume_cap_quantity(row: Mapping[str, Any], cap_percent: float) -> int:
    """Exact ``floor(reference_volume * percent / 100)`` bounded for both engines."""
    ref = reference_volume(row)
    if ref is None or cap_percent <= 0:
        return 0
    quantity = int(
        (Decimal(str(ref)) * Decimal(str(cap_percent)) / Decimal("100")).to_integral_value(
            rounding=ROUND_FLOOR
        )
    )
    return min(SIZING_QUANTITY_CEILING, max(0, quantity))


__all__ = ["reference_volume", "reference_volume_and_source", "volume_cap_quantity"]
