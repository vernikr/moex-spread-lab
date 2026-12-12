"""Compatibility facade for legacy shared strategy imports."""

from .calendar_support import (
    CALENDAR_EXIT_REASONS,
    CALENDAR_FILLS,
    ZSCORE_CALENDAR_OPTIONS,
    calendar_price,
    calendar_row_buffers,
    check_calendar_observations,
    elapsed_calendar_days,
    make_calendar_trade,
    row_ts_days,
)
from .fills import PRICE_FILLS
from .intent_validation import (
    IntentSpanTracker,
    build_date_index,
    evaluate_plugin_intents,
    validate_signal_payload,
)
from .pair_plugin_base import PairPluginBase
from .parameter_validation import (
    reject_unknown_options,
    require_finite_number,
    validate_parameter_map,
)
from .registry import (
    StrategyRegistry,
    calendar_proof_plugin_ids,
    carry_proof_plugin_ids,
    daily_pair_proof_plugin_ids,
    discover_strategies,
)
from .signals import ENTRY_BAND_NOTE_RU, NON_PRICE_SIGNAL_NOTE_RU, REFERENCE_WARNING


def population_rolling_stats(values: list[float]) -> tuple[float, float]:
    """Compatibility import for the pair mean-reversion rolling-statistics helper."""
    from .pair_mean_reversion.statistics import population_rolling_stats as calculate

    return calculate(values)


__all__ = [
    "CALENDAR_EXIT_REASONS",
    "CALENDAR_FILLS",
    "ENTRY_BAND_NOTE_RU",
    "NON_PRICE_SIGNAL_NOTE_RU",
    "PRICE_FILLS",
    "REFERENCE_WARNING",
    "ZSCORE_CALENDAR_OPTIONS",
    "IntentSpanTracker",
    "PairPluginBase",
    "StrategyRegistry",
    "build_date_index",
    "calendar_price",
    "calendar_proof_plugin_ids",
    "calendar_row_buffers",
    "carry_proof_plugin_ids",
    "check_calendar_observations",
    "daily_pair_proof_plugin_ids",
    "discover_strategies",
    "elapsed_calendar_days",
    "evaluate_plugin_intents",
    "make_calendar_trade",
    "population_rolling_stats",
    "reject_unknown_options",
    "require_finite_number",
    "row_ts_days",
    "validate_parameter_map",
    "validate_signal_payload",
]
