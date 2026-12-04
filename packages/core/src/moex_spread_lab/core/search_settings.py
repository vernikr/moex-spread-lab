"""Shape-level validators for persisted search-only preferences (no strategy dependency)."""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from typing import Any, cast

from .constants import MAX_OPTUNA_TRIALS
from .w0 import W0Error

SEARCH_SETTING_KEYS = frozenset(
    {
        "optuna_trials",
        "optuna_startup_trials",
        "search_start_parameters",
        "search_parameter_bounds",
    }
)

# The bundled typeshed stub types frozendict.__init__ without arguments.
freeze = cast(Callable[[Mapping[str, Any]], frozendict[str, Any]], frozendict)


def finite_number(value: object) -> bool:
    """A JSON number the float engines can represent; huge integers overflow ``float``."""
    if type(value) is float:
        return math.isfinite(value)
    if type(value) is not int:
        return False
    try:
        return math.isfinite(float(value))
    except OverflowError:
        return False


def thawed(value: Any) -> Any:
    """Detached plain-``dict`` copy of a frozen settings map (JSON/editor shaped)."""
    if isinstance(value, Mapping):
        return {key: thawed(item) for key, item in cast(Mapping[str, Any], value).items()}
    return value


def startup_trials(value: object) -> int:
    if type(value) is not int or not 0 <= value <= MAX_OPTUNA_TRIALS:
        raise W0Error(f"Разогрев Optuna: целое от 0 до {MAX_OPTUNA_TRIALS}.")
    return value


def parameter_bounds(value: object) -> frozendict[str, Any]:
    if not isinstance(value, Mapping):
        raise W0Error("Границы поиска должны быть объектом по стратегиям.")
    result: dict[str, frozendict[str, Any]] = {}
    for strategy, params in cast(Mapping[object, Any], value).items():
        if not isinstance(strategy, str) or not isinstance(params, Mapping):
            raise W0Error("Некорректные границы поиска.")
        clean: dict[str, frozendict[str, Any]] = {}
        for name, bounds in cast(Mapping[object, Any], params).items():
            if not isinstance(name, str) or not isinstance(bounds, Mapping):
                raise W0Error("Некорректные границы параметра.")
            clean[name] = _bound(cast(Mapping[str, Any], bounds))
        result[strategy] = freeze(clean)
    return freeze(result)


def _bound(bound: Mapping[str, Any]) -> frozendict[str, Any]:
    if set(bound) != {"low", "high"} or not all(finite_number(v) for v in bound.values()):
        raise W0Error("Укажите конечные числовые low и high каждого параметра.")
    if bound["low"] > bound["high"]:
        raise W0Error("Нижняя граница поиска должна быть не выше верхней.")
    return freeze(bound)
