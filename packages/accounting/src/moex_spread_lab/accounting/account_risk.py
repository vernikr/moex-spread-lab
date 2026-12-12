"""EBS charge for observed undercovered margin; not a capital pre-screen."""

from __future__ import annotations

import math

from moex_spread_lab.core.constants import (
    DEFAULT_KEY_RATE,
    EBS_UNDERCOVERED_MARGIN_RATE_ADDON,
    MAX_KEY_RATE_FRACTION,
)
from moex_spread_lab.core.w0 import W0Error


class AccountRiskError(W0Error):
    pass


def _finite(value: object, name: str) -> float:
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value):
        raise AccountRiskError(f"{name} must be a finite number")
    return float(value)


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _key_rate(key_rate: object) -> float:
    rate = _finite(key_rate, "key rate")
    if rate < 0:
        raise AccountRiskError("key rate must be non-negative")
    if rate >= MAX_KEY_RATE_FRACTION:
        raise AccountRiskError("key rate must be a fraction such as 0.14, not a percentage")
    return rate


def ebs_undercovered_margin_charge(
    gross_margin: float,
    rub_cash: float,
    *,
    key_rate: float = DEFAULT_KEY_RATE,
    days: int = 1,
) -> float:
    margin = _finite(gross_margin, "margin")
    cash = _finite(rub_cash, "cash")
    if margin < 0 or cash < 0:
        raise AccountRiskError("margin and cash must be non-negative")
    rate = _key_rate(key_rate)
    if not _is_int(days) or days < 0:
        raise AccountRiskError("days must be a non-negative integer")
    return max(margin - cash, 0.0) * (rate + EBS_UNDERCOVERED_MARGIN_RATE_ADDON) * days / 365.0
