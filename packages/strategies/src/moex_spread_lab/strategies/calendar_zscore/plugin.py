from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from moex_spread_lab.core.constants import (
    DEFAULT_MEAN_REVERSION_ENTRY_Z,
    DEFAULT_MEAN_REVERSION_EXIT_Z,
    DEFAULT_MEAN_REVERSION_WINDOW,
    EXIT_Z_MAX,
    EXIT_Z_MIN,
    EXIT_Z_STEP,
    EXPANDING_WINDOW_SENTINEL,
    MEAN_REVERSION_ENTRY_Z_MAX,
    MEAN_REVERSION_ENTRY_Z_MIN,
    MEAN_REVERSION_ENTRY_Z_STEP,
    MEAN_REVERSION_WINDOW_MAX,
    MEAN_REVERSION_WINDOW_STEP,
)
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
from ..calendar_support import ZSCORE_CALENDAR_OPTIONS
from .engine import compute_calendar_zscore_entry_bands, zscore_trades


def _schema(_self: object, context: InstrumentContext | None = None) -> tuple[ParameterSpec, ...]:
    label = "Окно · баров" if context and context.timeframe == "1h" else "Окно · дней"
    return (
        ParameterSpec(
            "window",
            label,
            "int",
            DEFAULT_MEAN_REVERSION_WINDOW,
            EXPANDING_WINDOW_SENTINEL,
            MEAN_REVERSION_WINDOW_MAX,
            MEAN_REVERSION_WINDOW_STEP,
        ),
        ParameterSpec(
            "entry_z",
            "Вход · z",
            "float",
            DEFAULT_MEAN_REVERSION_ENTRY_Z,
            MEAN_REVERSION_ENTRY_Z_MIN,
            MEAN_REVERSION_ENTRY_Z_MAX,
            MEAN_REVERSION_ENTRY_Z_STEP,
        ),
        ParameterSpec(
            "exit_z",
            "Выход · z",
            "float",
            DEFAULT_MEAN_REVERSION_EXIT_Z,
            EXIT_Z_MIN,
            EXIT_Z_MAX,
            EXIT_Z_STEP,
        ),
    )


def _scan(scan: CalendarScan) -> list[dict[str, Any]]:
    period = "monthly" if scan.monthly else "quarterly"
    parameters = {**ZSCORE_CALENDAR_OPTIONS[period], **scan.params}
    return zscore_trades(
        scan.rows,
        delay=scan.delay,
        fill=scan.quote,
        z_cache=scan.window.extra.get("z_cache"),
        z_cache_key=scan.window.extra.get("z_cache_key"),
        entry_z=float(parameters["entry_z"]),
        exit_z=float(parameters["exit_z"]),
        window=int(parameters["window"]),
        max_hold_days=int(parameters["max_hold_days"]),
        close_before=int(parameters["close_before"]),
        skip_dividend_windows=False,
        close_at_end=True,
    )


def _check(
    _self: object,
    window: WindowSnapshot,
    settings: ResearchSettings | None = None,
) -> CompatibilityVerdict:
    del _self, settings
    return calendar_compatibility(window)


class CalendarZscorePlugin:
    strategy_id = "zscore_mean_reversion"
    family_id = "mean_reversion"
    label_ru = "Возврат к среднему · z-скор"
    short_label_ru = "возврат к среднему"
    supported_universes = frozenset({CALENDAR_UNIVERSE})
    supported_fills: tuple[str, ...] = ("next_open", "next_close", "reference_same_bar")
    requires_daily_bars = False
    family_parameter_aliases: Mapping[str, str] = {"lookback": "window"}
    ui_field_order: tuple[str, ...] = ("entry_z", "exit_z", "window")
    proof_adapter: str | None = "calendar_price_intents.v1"
    trust_tier = "builtin"
    monthly_defaults = True
    band_keys: tuple[str, ...] = ("window", "entry_z", "exit_z")
    parameter_schema = _schema
    evaluate_intents = calendar_evaluate_intents
    validate_parameters = calendar_parameters
    compute_entry_bands = calendar_entry_bands
    check_compatibility = _check
    scan_trades = staticmethod(_scan)
    band_engine = staticmethod(compute_calendar_zscore_entry_bands)


PLUGIN: CalendarStrategyPlugin = CalendarZscorePlugin()
