"""Live-schema validation and grid-preserving intersection of Optuna search domains."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from moex_spread_lab.core.settings import ResearchSettings
from moex_spread_lab.core.w0 import W0Error
from moex_spread_lab.strategies.base import validate_parameter_map

from .landscape import Axis
from .strategy_catalog import get_strategy_registry


def validate_search_settings(settings: ResearchSettings) -> None:
    registry = get_strategy_registry()
    for strategy in (
        settings.search_start_parameters.keys() | settings.search_parameter_bounds.keys()
    ):
        if strategy not in registry:
            raise W0Error(f"Неизвестная стратегия начальных параметров: {strategy}")
        schema = registry.get(strategy).parameter_schema()
        specs = {s.name: s for s in schema}
        starts = validate_parameter_map(settings.search_start_parameters.get(strategy, {}), schema)
        for name, bounds in settings.search_parameter_bounds.get(strategy, {}).items():
            if name not in specs:
                raise W0Error(f"{strategy}: неизвестный параметр границ {name}")
            spec = specs[name]
            if not spec.contains(bounds["low"]) or not spec.contains(bounds["high"]):
                raise W0Error(
                    f"{strategy}/{name}: границы должны лежать в диапазоне {spec.min_value}–{spec.max_value} с шагом {spec.step}"
                )
            if not bounds["low"] <= starts[name] <= bounds["high"]:
                raise W0Error(f"{strategy}/{name}: начальная точка должна лежать между low и high")


def restrict_axes(axes: Mapping[str, Axis], bounds: Mapping[str, Any]) -> dict[str, Axis]:
    result = dict(axes)
    for name, bound in bounds.items():
        if name not in axes:
            raise W0Error(f"Неизвестный параметр границ поиска: {name}")
        axis = axes[name]
        low, high = max(axis.low, bound["low"]), min(axis.high, bound["high"])
        if low > high:
            raise W0Error(f"{name}: пустое пересечение границ поиска и ограничений окна.")
        result[name] = Axis(low, high, axis.step, axis.kind)
    return result


def search_metadata(settings: ResearchSettings) -> dict[str, Any]:
    return {
        key: getattr(settings, key)
        for key in (
            "optuna_trials",
            "optuna_startup_trials",
            "search_start_parameters",
            "search_parameter_bounds",
        )
    }
