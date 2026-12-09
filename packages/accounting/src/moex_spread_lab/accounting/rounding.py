"""Plain half-even cent rounding shared by the sizing mirrors (#506 Wave 3)."""

from __future__ import annotations

from math import copysign, isfinite

from moex_spread_lab.core.constants import CENT_SCALE


def round2(value: float) -> float:
    """Round money to cents, half-even on the binary double.

    Bit-for-bit with the C ``round2`` (``rint(x*100)/100``): NaN/Inf pass
    through unchanged and ``-0.0`` is preserved. Diverges from ``round(x, 2)``
    only on exact decimal tie representations (at most 0.01 RUB), accepted by
    the owner for #506.
    """
    if not isfinite(value):
        return value
    scaled = round(value * CENT_SCALE)
    if scaled == 0:
        return copysign(0.0, value)
    return scaled / CENT_SCALE
