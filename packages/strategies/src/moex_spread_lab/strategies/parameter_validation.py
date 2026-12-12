"""Fail-closed strategy parameter and option validation."""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any, cast

from moex_spread_lab.core.contracts import ParameterSpec
from moex_spread_lab.core.w0 import W0Error


def validate_parameter_map(
    raw: Any,
    schema: tuple[ParameterSpec, ...],
) -> dict[str, Any]:
    """Validate and merge raw parameter overrides against a ``ParameterSpec`` schema."""
    if raw is None:
        raw = {}
    if not isinstance(raw, Mapping):
        raise W0Error("Переданы параметры другой стратегии")
    raw = cast(Mapping[str, Any], raw)
    by_name = {spec.name: spec for spec in schema}
    if set(raw.keys()) - set(by_name.keys()):
        raise W0Error("Переданы параметры другой стратегии")
    resolved: dict[str, Any] = {spec.name: spec.default for spec in schema}
    for name, value in raw.items():
        spec = by_name[name]
        if not spec.contains(value):
            raise W0Error(f"{name}: допустимый диапазон {spec.min_value}–{spec.max_value}")
        resolved[name] = int(value) if spec.kind == "int" else float(value)
    if (
        "entry_z" in resolved
        and "exit_z" in resolved
        and float(resolved["exit_z"]) >= float(resolved["entry_z"])
    ):
        raise W0Error("Порог выхода должен быть ниже порога входа")
    return resolved


def reject_unknown_options(options: Mapping[str, Any], allowed: set[str] | frozenset[str]) -> None:
    if unknown := set(options) - set(allowed):
        raise TypeError(f"unexpected keyword argument(s): {sorted(unknown)}")


def require_finite_number(
    value: Any,
    msg: str = "Требуется конечное числовое значение.",
    *,
    positive: bool = False,
) -> float:
    """Validate that ``value`` is a finite int/float (excluding bool)."""
    try:
        if type(value) not in (int, float):
            raise ValueError
        num = float(value)
        if not math.isfinite(num) or (positive and num <= 0):
            raise ValueError
        return num
    except (OverflowError, ValueError):
        raise W0Error(msg) from None


__all__ = ["reject_unknown_options", "require_finite_number", "validate_parameter_map"]
