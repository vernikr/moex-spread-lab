"""Temporary calculation coverage, independent of raw exchange query identities (#423)."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from .w0 import W0Error

POLICY_VERSION = "fx-funding-support.v1"
FX_PERPETUALS = frozenset({"CNYRUBF", "USDRUBF", "EURRUBF"})
FX_SUPPORTED_FROM = "2022-12-05"
UNSUPPORTED_REASON = "historical_fx_swap_unsupported"


def supported_day(secid: str, day: str) -> bool:
    return secid not in FX_PERPETUALS or day[:10] >= FX_SUPPORTED_FROM


def support_metadata(secid: str, days: Iterable[str]) -> dict[str, Any]:
    """Declare retained source coverage separately from the effective calculation cut."""
    if secid not in FX_PERPETUALS:
        return {}
    original = sorted({d[:10] for d in days})
    effective = [d for d in original if supported_day(secid, d)]
    return {
        "policy": POLICY_VERSION,
        "reason_code": UNSUPPORTED_REASON,
        "secid": secid,
        "supported_from": FX_SUPPORTED_FROM,
        "requested_from": original[0] if original else None,
        "requested_till": original[-1] if original else None,
        "effective_from": effective[0] if effective else None,
        "effective_till": effective[-1] if effective else None,
        "excluded_dates": len(original) - len(effective),
        "initial_position": "flat",
        "warmup": "effective_window_only",
    }


def require_supported_days(secid: str, days: Iterable[str]) -> None:
    """Reject explicit unsupported calculation requests; never silently move an entry."""
    if any(not supported_day(secid, d) for d in days):
        raise W0Error(unsupported_message(secid))


def support_range(secid: str, start: str, end: str) -> dict[str, Any]:
    """Range policy for a plan without a session inventory; do not invent day counts."""
    info = support_metadata(secid, (start, end))
    if info:
        info.pop("excluded_dates")
        info["effective_from"] = max(start, FX_SUPPORTED_FROM) if end >= FX_SUPPORTED_FROM else None
        info["effective_till"] = end if end >= FX_SUPPORTED_FROM else None
    return info


def unsupported_message(secid: str) -> str:
    return (
        f"{UNSUPPORTED_REASON}: {secid} — расчёт поддерживается с {FX_SUPPORTED_FROM}; "
        "для более ранних дат нет подтверждённых исторических своп-пунктов."
    )


def require_clipped_sample(support: dict[str, Any], observations: int) -> None:
    """A narrowed full window must still be a usable sample; prefix cuts are separate."""
    if support.get("excluded_dates") and observations < 2:
        raise W0Error(
            "few_supported_observations: после ограничения истории осталось меньше двух расчётных дат."
        )
