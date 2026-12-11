from __future__ import annotations

import math
from typing import Any

from moex_spread_lab.core.contracts import (
    CompatibilityVerdict,
    InstrumentContext,
    ParameterSpec,
    WindowSnapshot,
)
from moex_spread_lab.core.settings import ResearchSettings

from ..calendar_eval import (
    CALENDAR_UNIVERSE,
    CalendarScan,
    CalendarStrategyPlugin,
    calendar_compatibility,
    calendar_entry_bands,
    calendar_evaluate_intents,
    calendar_parameters,
)
from .engine import compute_ruonia_entry_bands, convergence_trades

_SCHEMA = (ParameterSpec("threshold_pp", "Порог · п.п. от RUONIA", "float", 1.0, 0.1, 1e1, 0.1),)
_CONVERGENCE_ASSETS = frozenset({"SR", "GZ"})


def _precheck(window: WindowSnapshot) -> CompatibilityVerdict | None:
    convergence = window.extra.get("convergence")
    if convergence is False or (convergence is None and window.asset not in _CONVERGENCE_ASSETS):
        return CompatibilityVerdict(False, "Для этого актива не предусмотрена стратегия RUONIA.")
    return None


def _series_usable(eligible: list[dict[str, Any]]) -> bool:
    return any(math.isfinite(float(row.get("dev_pp", math.nan))) for row in eligible)


def _scan(scan: CalendarScan) -> list[dict[str, Any]]:
    return convergence_trades(
        scan.rows,
        threshold=float(scan.params["threshold_pp"]),
        delay=scan.delay,
        fill=scan.quote,
        close_at_end=True,
        z_cache=scan.window.extra.get("z_cache"),
        z_cache_key=scan.window.extra.get("z_cache_key"),
    )


def _schema(_self: object, context: InstrumentContext | None = None) -> tuple[ParameterSpec, ...]:
    del context
    return _SCHEMA


def _check(
    _self: object,
    window: WindowSnapshot,
    settings: ResearchSettings | None = None,
) -> CompatibilityVerdict:
    del _self, settings
    return calendar_compatibility(
        window,
        precheck=_precheck,
        series_usable=_series_usable,
        unavailable_reason="RUONIA deviation series is unavailable",
    )


class CalendarRuoniaPlugin:
    strategy_id = "convergence_to_ruonia"
    family_id = "convergence_to_ruonia"
    label_ru = "Сходимость к справедливой цене RUONIA"
    short_label_ru = "сходимость к RUONIA"
    supported_universes = frozenset({CALENDAR_UNIVERSE})
    supported_fills: tuple[str, ...] = ("next_open", "next_close", "reference_same_bar")
    requires_daily_bars = False
    required_asset_capability: str | None = "convergence"
    proof_adapter: str | None = "calendar_price_intents.v1"
    trust_tier = "builtin"
    incompatible_reason = "incompatible RUONIA window"
    band_keys: tuple[str, ...] = ("threshold_pp",)
    scan_trades = staticmethod(_scan)
    band_engine = staticmethod(compute_ruonia_entry_bands)
    parameter_schema = _schema
    validate_parameters = calendar_parameters
    check_compatibility = _check
    evaluate_intents = calendar_evaluate_intents
    compute_entry_bands = calendar_entry_bands


PLUGIN: CalendarStrategyPlugin = CalendarRuoniaPlugin()
