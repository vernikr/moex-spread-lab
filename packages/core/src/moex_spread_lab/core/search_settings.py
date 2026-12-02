"""Shape-level validators for persisted search-only preferences (no strategy dependency)."""

from __future__ import annotations

import math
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


def startup_trials(value: object) -> int:
    if type(value) is not int or not 0 <= value <= MAX_OPTUNA_TRIALS:
        raise W0Error(f"Разогрев Optuna: целое от 0 до {MAX_OPTUNA_TRIALS}.")
    return value


def parameter_bounds(value: object) -> dict[str, dict[str, dict[str, Any]]]:
    if not isinstance(value, dict):
        raise W0Error("Границы поиска должны быть объектом по стратегиям.")
    result: dict[str, dict[str, dict[str, Any]]] = {}
    for strategy, params in cast(dict[object, Any], value).items():
        if not isinstance(strategy, str) or not isinstance(params, dict):
            raise W0Error("Некорректные границы поиска.")
        clean: dict[str, dict[str, Any]] = {}
        for name, bounds in cast(dict[object, Any], params).items():
            if not isinstance(name, str) or not isinstance(bounds, dict):
                raise W0Error("Некорректные границы параметра.")
            clean[name] = _bound(cast(dict[str, Any], bounds))
        result[strategy] = clean
    return result


def _bound(bound: dict[str, Any]) -> dict[str, Any]:
    if bound.keys() != {"low", "high"} or any(
        type(v) not in (int, float) or not math.isfinite(v) for v in bound.values()
    ):
        raise W0Error("Укажите конечные числовые low и high каждого параметра.")
    if bound["low"] > bound["high"]:
        raise W0Error("Нижняя граница поиска должна быть не выше верхней.")
    return dict(bound)
