"""Owner-approved temporary margin assumption, not exchange or broker requirements."""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from typing import Any

from .w0 import W0Error

MARGIN_METHOD = "constant_10pct_larger_leg"
MARGIN_RATE = 0.10


def margin_metadata() -> dict[str, str | float]:
    return {"margin_method": MARGIN_METHOD, "margin_rate": MARGIN_RATE}


def _number(value: Any, label: str, *, positive: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise W0Error(f"Missing or invalid margin input: {label}")
    result = float(value)
    if not math.isfinite(result) or (positive and result <= 0):
        raise W0Error(f"Missing or invalid margin input: {label}")
    return result


def pair_margin(near_notional_rub: float, far_notional_rub: float) -> float:
    """Notionals already include each leg's quantity and RUB conversion."""
    near = _number(near_notional_rub, "near RUB notional")
    far = _number(far_notional_rub, "far RUB notional")
    return MARGIN_RATE * max(abs(near), abs(far))


def leg_notional(contract: Mapping[str, Any], price: float, quantity: float = 1) -> float:
    """tick_value / tick_size is the RUB price-point multiplier used by pair P&L."""
    point = _number(contract.get("tick_value"), "RUB tick value", positive=True) / _number(
        contract.get("tick_size"), "tick size", positive=True
    )
    return _number(price, "leg price") * point * _number(quantity, "leg quantity")


def contracts_margin(
    near: Mapping[str, Any],
    far: Mapping[str, Any],
    near_price: float,
    far_price: float,
    quantity: float = 1,
) -> float:
    return pair_margin(
        leg_notional(near, near_price, quantity), leg_notional(far, far_price, quantity)
    )


def maximum_contracts_margin(
    near: Mapping[str, Any],
    far: Mapping[str, Any],
    price_pairs: Iterable[tuple[float, float]],
) -> float:
    """Ex-post window diagnostic only; never an entry-sizing reference."""
    margins = (contracts_margin(near, far, a, b) for a, b in price_pairs)
    result = max(margins, default=None)
    if result is None:
        raise W0Error("No synchronized valuation marks for window margin")
    return result
