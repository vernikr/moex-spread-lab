"""Read-only price inspection, explicitly separate from a financial proof."""

from __future__ import annotations

import math
from typing import Any

from moex_spread_lab.core.settings import ResearchSettings
from moex_spread_lab.core.w0 import W0Error
from moex_spread_lab.data.lake.bar_types import DataLakeError

from .request_validation import identity


def window_context(service: Any, request: dict[str, Any]) -> dict[str, Any]:
    target = identity(request)
    settings = ResearchSettings.load(service.root)
    catalog = service.catalog(settings)
    legs: list[dict[str, Any]] = []
    errors: list[str] = []
    if target["universe"] == "pair_screen":
        meta = next((p for p in catalog["pair_screen"]["pairs"] if p["id"] == target["pair"]), None)
        if meta is None:
            raise W0Error("Окно отсутствует в локальном каталоге.")
        start = meta.get("price_coverage", {}).get("from") or meta.get("history_support", {}).get(
            "requested_from"
        )
        end = meta.get("expiry") or meta.get("to")
        for secid in (meta["near"], meta["far"]):
            try:
                summary = service.screener_inputs.summary(target["pair"], secid, settings.timeframe)
                points = [
                    {"time": t, "value": float(v)}
                    for t, v in sorted(summary["closes"].items())
                    if (not start or t[:10] >= start)
                    and (not end or t[:10] <= end)
                    and type(v) in (int, float)
                    and math.isfinite(v)
                ]
                legs.append({"secid": secid, "points": points})
            except (W0Error, DataLakeError, OSError) as exc:
                errors.append(f"{secid}: локальные цены недоступны ({type(exc).__name__}).")
    else:
        meta = {"pair": target["pair"], "asset": target["asset"]}
        try:
            window = service.calendar_data.window(
                target["asset"], target["pair"], settings.timeframe
            )
            for side in ("near", "far"):
                points = [
                    {"time": r["date"], "value": r[f"{side}_close"]}
                    for r in window["rows"]
                    if r.get(f"{side}_close") is not None
                ]
                legs.append({"secid": window[side], "points": points})
            meta.update({k: v for k, v in window.items() if k != "rows"})
        except (W0Error, DataLakeError, OSError) as exc:
            errors.append(f"Локальные цены окна недоступны ({type(exc).__name__}).")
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
