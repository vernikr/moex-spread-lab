"""Live-schema validation and grid-preserving intersection of Rustuna search domains."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from moex_spread_lab.core.settings import ResearchSettings
from moex_spread_lab.core.w0 import W0Error
from moex_spread_lab.strategies.parameter_validation import validate_parameter_map

from .landscape import Axis
from .strategy_catalog import get_strategy_registry


def _validate_window_bound(
    strategy: str,
    name: str,
    bounds: Mapping[str, Any],
    specs: Mapping[str, Any],
) -> None:
    if (
        name in {"lookback", "window"}
        and "entry_z" in specs
        and "exit_z" in specs
        and (bounds["low"] == 1 or bounds["high"] == 1)
    ):
        raise W0Error(f"{strategy}/{name}: используйте 0 или не менее 2 наблюдений")


def _validate_parameter_bound(
    strategy: str,
    name: str,
    bounds: Mapping[str, Any],
    specs: Mapping[str, Any],
    starts: Mapping[str, Any],
) -> None:
    if name not in specs:
        raise W0Error(f"{strategy}: неизвестный параметр границ {name}")
    spec = specs[name]
    if not spec.contains(bounds["low"]) or not spec.contains(bounds["high"]):
        raise W0Error(
            f"{strategy}/{name}: границы должны лежать в диапазоне {spec.min_value}–{spec.max_value} с шагом {spec.step}"
        )
    _validate_window_bound(strategy, name, bounds, specs)
    if not bounds["low"] <= starts[name] <= bounds["high"]:
        raise W0Error(f"{strategy}/{name}: начальная точка должна лежать между low и high")


def validate_search_settings(settings: ResearchSettings) -> None:
    registry = get_strategy_registry()
    strategies = settings.search_start_parameters.keys() | settings.search_parameter_bounds.keys()
    for strategy in strategies:
        if strategy not in registry:
            raise W0Error(f"Неизвестная стратегия начальных параметров: {strategy}")
        schema = registry.get(strategy).parameter_schema()
        specs = {spec.name: spec for spec in schema}
        starts = validate_parameter_map(settings.search_start_parameters.get(strategy, {}), schema)
        bounds_for_strategy = settings.search_parameter_bounds.get(strategy, {})
        for name, bounds in bounds_for_strategy.items():
            _validate_parameter_bound(strategy, name, bounds, specs, starts)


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
