"""State and exact helpers for volume-capped partial exits."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, NamedTuple

from .rounding import round2


@dataclass(slots=True)
class ExitFillLog:
    fills: list[dict[str, Any]]
    final_fill: dict[str, Any]
    delay_bars: int = 0


class ExitFillInput(NamedTuple):
    fill: dict[str, Any]
    costs: dict[str, float]
    aggregate_costs: dict[str, float]
    quantity: int
    remaining_quantity: int
    reference_volume: float | None
    reference_volume_source: str | None
    volume_cap: int
    terminal: bool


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
    fill_log: ExitFillLog
    gross: float = 0.0
    gross_static: float = 0.0
    funding: float = 0.0
    exit_costs: dict[str, float] = field(default_factory=dict)
    had_partial_or_delayed_exit: bool = False


def append_exit_fill(
    log: ExitFillLog,
    item: ExitFillInput | None,
    fill_index: int,
    planned_exit_index: int,
) -> None:
    log.delay_bars = max(log.delay_bars, fill_index - planned_exit_index)
    if item is None:
        return
    record = {**item.fill, "costs": item.costs, "quantity": item.quantity}
    record.update(
        remaining_quantity=item.remaining_quantity,
        reference_volume=item.reference_volume,
        reference_volume_source=item.reference_volume_source,
        volume_cap=item.volume_cap,
        kind="terminal_mark"
        if item.terminal
        else ("partial" if item.remaining_quantity else "final"),
        executed=not item.terminal,
    )
    log.fills.append(record)
    log.final_fill = {**item.fill, "costs": dict(item.aggregate_costs)}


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
    "ExitFillInput",
    "ExitFillLog",
    "TradeState",
    "add_costs",
    "append_exit_fill",
    "remaining_reserve",
    "scaled_costs",
    "total_cost",
]
