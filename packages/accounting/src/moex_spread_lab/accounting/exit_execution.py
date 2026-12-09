"""State and exact helpers for volume-capped partial exits."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .rounding import round2


@dataclass(slots=True)
class TradeState:
    trade: dict[str, Any]
    sign: int
    mark: float
    margin: float
    exit_reserve: float
    remaining: int
    planned_exit_index: int
    original_open_at_end: bool
    entry_unit_costs: dict[str, float]
    gross: float = 0.0
    gross_static: float = 0.0
    funding: float = 0.0
    exit_costs: dict[str, float] = field(default_factory=dict)
    had_partial_or_delayed_exit: bool = False


def scaled_costs(unit_costs: dict[str, float], quantity: int) -> dict[str, float]:
    """Round every tariff component exactly as a normal side fill does."""
    return {key: round2(value * quantity) for key, value in unit_costs.items()}


def total_cost(costs: dict[str, float]) -> float:
    total = 0.0
    for value in costs.values():
        total += value
    return total


def remaining_reserve(unit_costs: dict[str, float], quantity: int) -> float:
    """Entry-priced exit reserve still belonging to an unclosed quantity."""
    return total_cost(scaled_costs(unit_costs, quantity))


def add_costs(total: dict[str, float], increment: dict[str, float]) -> None:
    """Accumulate already-rounded fill components without compensated summation."""
    for key, value in increment.items():
        total[key] = round2(total.get(key, 0.0) + value)


__all__ = [
    "TradeState",
    "add_costs",
    "remaining_reserve",
    "scaled_costs",
    "total_cost",
]
