"""Owner-approved temporary margin assumption, not exchange or broker requirements."""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from typing import Any

from moex_spread_lab.core.constants import (
    MARGIN_RATE,
)

from .w0 import W0Error

MARGIN_METHOD = "constant_10pct_larger_leg"


def margin_metadata() -> dict[str, str | float]:
    return {"margin_method": MARGIN_METHOD, "margin_rate": MARGIN_RATE}


def _number(value: Any, label: str, *, positive: bool = False) -> float:
    if type(value) not in (int, float):
        raise W0Error(f"Missing or invalid margin input: {label}")
    result = float(value)
    if not math.isfinite(result) or (positive and result <= 0):
        raise W0Error(f"Missing or invalid margin input: {label}")
    return result


def pair_margin(near_notional_rub: float, far_notional_rub: float) -> float:
    """Notionals already include each leg's quantity and RUB conversion."""
    if type(near_notional_rub) not in (float, int) or not math.isfinite(
        near := float(near_notional_rub)
    ):
        raise W0Error("Missing or invalid margin input: near RUB notional")
    if type(far_notional_rub) not in (float, int) or not math.isfinite(
        far := float(far_notional_rub)
    ):
        raise W0Error("Missing or invalid margin input: far RUB notional")
    return MARGIN_RATE * (abs(near) if abs(near) >= abs(far) else abs(far))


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


def _finite_price(value: Any) -> float:
    if type(value) not in (float, int) or not math.isfinite(price := float(value)):
        raise W0Error("Missing or invalid margin input: leg price")
    return abs(price)


def maximum_contracts_margin(
    near: Mapping[str, Any],
    far: Mapping[str, Any],
    price_pairs: Iterable[tuple[float, float]],
) -> float:
    """Ex-post window diagnostic only; never an entry-sizing reference."""
    iterator = iter(price_pairs)
    first = next(iterator, None)
    if first is None:
        raise W0Error("No synchronized valuation marks for window margin")
    near_point = _number(near.get("tick_value"), "RUB tick value", positive=True) / _number(
        near.get("tick_size"), "tick size", positive=True
    )
    far_point = _number(far.get("tick_value"), "RUB tick value", positive=True) / _number(
        far.get("tick_size"), "tick size", positive=True
    )
    max_near = _finite_price(first[0])
    max_far = _finite_price(first[1])
    for near_px, far_px in iterator:
        if type(near_px) not in (float, int) or not math.isfinite(near_f := float(near_px)):
            raise W0Error("Missing or invalid margin input: leg price")
        abs_near = abs(near_f)
        if abs_near > max_near:
            max_near = abs_near
        if type(far_px) not in (float, int) or not math.isfinite(far_f := float(far_px)):
            raise W0Error("Missing or invalid margin input: leg price")
        abs_far = abs(far_f)
        if abs_far > max_far:
            max_far = abs_far
    return MARGIN_RATE * max(max_near * near_point, max_far * far_point)
