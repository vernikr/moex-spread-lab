"""Exact contract identity and explicit, field-level tick-size assumptions."""

from __future__ import annotations

import math
from datetime import date
from typing import Any

from .iss_http import IssIntakeError


def description(payload: dict[str, Any], secid: str) -> dict[str, str]:
    block = payload.get("description", {})
    rows = [dict(zip(block.get("columns", []), r, strict=True)) for r in block.get("data", [])]
    fields = {r["name"]: r["value"] for r in rows}
    if fields.get("SECID") != secid:
        raise IssIntakeError("contract_terms_missing: description identity mismatch")
    return fields


def positive(value: Any) -> float:
    try:
        number = float(value) if not isinstance(value, bool) else 0.0
    except (ValueError, TypeError):
        number = 0.0
    if not math.isfinite(number) or number <= 0:
        raise IssIntakeError("contract_terms_missing: invalid lot/tick economics")
    return number


def contract_record(
    fields: dict[str, str],
    exact: dict[str, Any] | None,
    donor: dict[str, Any] | None,
    source: dict[str, Any],
) -> dict[str, Any]:
    secid = fields["SECID"]
    lot = positive(fields.get("LOTSIZE"))
    if not lot.is_integer():
        raise IssIntakeError("contract_terms_missing: fractional lot")
    expiry = fields.get("LSTDELDATE") or fields.get("LSTTRADE")
    if not expiry:
        raise IssIntakeError("contract_terms_missing: expiry")
    date.fromisoformat(expiry)
    tick_source = exact if exact and exact.get("tick_size") else donor
    if tick_source is None:
        raise IssIntakeError("contract_terms_missing: no tick-size evidence")
    tick = positive(tick_source.get("tick_size"))
    fallback = tick_source is donor
    if fallback and (
        donor is None
        or donor.get("asset_code") != fields.get("ASSETCODE")
        or positive(donor.get("lot_size")) != lot
        or str(donor.get("expiry", "")) < date.today().isoformat()
    ):
        raise IssIntakeError("contract_terms_missing: incompatible tick donor")
    tick_value = _tick_value(fields, tick, lot, fallback, exact)
    return {
        **(exact or {}),
        "secid": secid,
        "stable_id": f"moex:RFUD:{secid}:{expiry}",
        "board": "RFUD",
        "asset_code": fields.get("ASSETCODE"),
        "security": fields.get("SHORTNAME"),
        "first_trade": fields.get("FRSTTRADE"),
        "expiry": expiry,
        "lot_size": int(lot),
        "quote_unit": fields.get("UNIT"),
        "tick_size": tick,
        "tick_value": tick_value,
        "initial_margin": None,
        "source_vintage": "exact_description_with_current_tick_fallback"
        if fallback
        else "exact_description",
        "historical_evidence": False,
        "historical_specification_basis": "current_contract_tick_fallback"
        if fallback
        else "exact_contract",
        "tick_size_source": {
            "basis": "current_contract_fallback" if fallback else "exact_contract",
            "secid": tick_source["secid"],
            "source": tick_source.get("source"),
            "historical_tick_confirmed": not fallback,
        },
        "source": source,
    }


def _tick_value(
    fields: dict[str, str], tick: float, lot: float, fallback: bool, exact: dict[str, Any] | None
) -> float:
    unit = fields.get("UNIT", "").lower().strip()
    if unit.startswith("в российских рублях за 1 "):
        return tick * lot
    if not fallback and exact is not None:
        return positive(exact.get("tick_value"))
    raise IssIntakeError("contract_terms_missing: unsupported quote unit for RUB multiplier")
