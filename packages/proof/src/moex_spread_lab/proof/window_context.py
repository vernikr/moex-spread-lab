"""Read-only price inspection, explicitly separate from a financial proof."""

from __future__ import annotations

import math
from typing import Any, cast

from moex_spread_lab.core.settings import ResearchSettings
from moex_spread_lab.core.w0 import W0Error
from moex_spread_lab.data.lake.bar_types import DataLakeError

from .request_validation import identity


def _clip_to_shared_tail(legs: list[dict[str, Any]]) -> None:
    """Without a known window end, stop every leg at the earliest last bar of any leg.

    A perpetual leg keeps trading long after its dated partner expires; without this
    bound an expired, unavailable pair would plot years of post-expiry perpetual bars.
    """
    tails = [leg["points"][-1]["time"][:10] for leg in legs if leg["points"]]
    if len(tails) < len(legs) or not tails:
        return
    end = min(tails)
    for leg in legs:
        leg["points"] = [p for p in leg["points"] if p["time"][:10] <= end]


def _finite_points(
    closes: dict[str, Any], start: str | None, end: str | None
) -> list[dict[str, Any]]:
    return [
        {"time": t, "value": float(v)}
        for t, v in sorted(closes.items())
        if (not start or t[:10] >= start)
        and (not end or t[:10] <= end)
        and type(v) in (int, float)
        and math.isfinite(v)
    ]


def _pair_context(
    service: Any, target: dict[str, str], timeframe: str, catalog: dict[str, Any]
) -> tuple[dict[str, Any], list[dict[str, Any]], list[str]]:
    meta = next((p for p in catalog["pair_screen"]["pairs"] if p["id"] == target["pair"]), None)
    if meta is None:
        raise W0Error("Окно отсутствует в локальном каталоге.")
    coverage = cast(dict[str, Any], meta.get("price_coverage") or {})
    support = cast(dict[str, Any], meta.get("history_support") or {})
    start = cast(str | None, coverage.get("from") or support.get("requested_from"))
    end = cast(str | None, meta.get("expiry") or meta.get("to") or coverage.get("to"))
    legs: list[dict[str, Any]] = []
    errors: list[str] = []
    for secid in (meta["near"], meta["far"]):
        try:
            summary = service.screener_inputs.summary(target["pair"], secid, timeframe)
            legs.append({"secid": secid, "points": _finite_points(summary["closes"], start, end)})
        except (W0Error, DataLakeError, OSError) as exc:
            errors.append(f"{secid}: локальные цены недоступны ({type(exc).__name__}).")
    if not end:
        _clip_to_shared_tail(legs)
    return meta, legs, errors


def _calendar_context(
    service: Any, target: dict[str, str], timeframe: str
) -> tuple[dict[str, Any], list[dict[str, Any]], list[str]]:
    meta: dict[str, Any] = {"pair": target["pair"], "asset": target["asset"]}
    legs: list[dict[str, Any]] = []
    try:
        window = service.calendar_data.window(target["asset"], target["pair"], timeframe)
        for side in ("near", "far"):
            # Raw contract quotes, as on the proof leg charts; `{side}_close` is the
            # lot-scaled ruble notional and would jump 10-1000x against them.
            points = [
                {"time": r["date"], "value": r[f"{side}_price"]}
                for r in window["rows"]
                if r.get(f"{side}_price") is not None
            ]
            legs.append({"secid": window[side], "points": points})
        meta.update({k: v for k, v in window.items() if k != "rows"})
    except (W0Error, DataLakeError, OSError) as exc:
        return meta, legs, [f"Локальные цены окна недоступны ({type(exc).__name__})."]
    return meta, legs, []


def window_context(service: Any, request: dict[str, Any]) -> dict[str, Any]:
    target = identity(request)
    settings = ResearchSettings.load(service.root)
    # Resolving the catalog also enforces the verified-mart gate for both universes.
    catalog = service.catalog(settings)
    meta, legs, errors = (
        _pair_context(service, target, settings.timeframe, catalog)
        if target["universe"] == "pair_screen"
        else _calendar_context(service, target, settings.timeframe)
    )
    return {
        "schema": "window-context.v1",
        "target": target,
        "timeframe": settings.timeframe,
        "metadata": meta,
        "legs": legs,
        "errors": errors,
        "financial_result": None,
        "notice": "Просмотр локальных цен, не симуляция. Сделки, доходность и фондирование не рассчитаны.",
    }
