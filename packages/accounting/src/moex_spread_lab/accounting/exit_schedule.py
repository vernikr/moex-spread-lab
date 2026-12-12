"""Payload reconstruction for the C99 volume-capped partial-exit replay."""

from __future__ import annotations

from collections.abc import Sequence
from copy import deepcopy
from dataclasses import dataclass, field
from typing import Any, Protocol, cast

from .exit_execution import (
    ExitFillInput,
    ExitFillLog,
    add_costs,
    append_exit_fill,
    scaled_costs,
)
from .volume_cap import reference_volume_and_source

type ScalarAcceptedTrade = tuple[int, int, float]


@dataclass(slots=True)
class ExitPlan:
    orig_idx: int
    trade: dict[str, Any]
    exit_idx: int
    remaining: int
    open_at_end: bool
    fill_log: ExitFillLog
    costs: dict[str, float] = field(default_factory=dict)


def trade_margin_hurdle(trade: dict[str, Any], marks: dict[str, float]) -> float:
    entry_day = trade["entry"]["date"]
    entry_mark = marks[entry_day]
    fills_obj = trade.get("exit_fills")
    if not isinstance(fills_obj, list) or not fills_obj:
        return trade["margin_rub"] * (marks[trade["exit"]["date"]] / entry_mark - 1)
    quantity = int(trade["quantity"])
    unit_margin = trade["margin_rub"] / quantity
    fills = cast(list[dict[str, Any]], fills_obj)
    return sum(
        unit_margin * int(fill["quantity"]) * (marks[fill["date"]] / entry_mark - 1)
        for fill in fills
    )


class _Terms(Protocol):
    settings: Any
    open_fill: bool

    def at_fill(
        self, fill: dict[str, Any], index: int, *, at_open: bool
    ) -> tuple[float, dict[str, float]]: ...

    def execution_fill(self, index: int, *, at_open: bool) -> dict[str, Any]: ...


class _ExitScheduleReplay:
    def __init__(
        self,
        intent_list: list[dict[str, Any]],
        accepted: list[ScalarAcceptedTrade],
        rows: list[dict[str, Any]],
        terms: _Terms,
        *,
        volume_caps: Sequence[int],
        payload: bool,
        funding_only: bool,
    ) -> None:
        self.rows = rows
        self.terms = terms
        self.volume_caps = volume_caps
        self.payload = payload
        self.funding_only = funding_only
        self.last_idx = len(rows) - 1
        date_to_idx = {str(row["date"]): i for i, row in enumerate(rows)}
        self.by_entry: dict[int, list[ExitPlan]] = {}
        self.plans: dict[int, dict[str, Any]] = {}
        self.states: list[ExitPlan] = []
        for orig_idx, quantity, _margin in accepted:
            trade = intent_list[orig_idx]
            entry_idx = date_to_idx[str(trade["entry"]["date"])]
            exit_idx = date_to_idx[str(trade["exit"]["date"])]
            plan: dict[str, Any] = {
                "events": [],
                "fills": [],
                "closed_quantity": 0,
                "remaining_quantity": quantity,
                "delay_bars": 0,
                "liquidity_unfilled": 0,
                "final_fill": deepcopy(trade["exit"]),
            }
            state = ExitPlan(
                orig_idx=orig_idx,
                trade=trade,
                exit_idx=exit_idx,
                remaining=quantity,
                open_at_end=bool(trade.get("open_at_end")),
                fill_log=ExitFillLog(fills=plan["fills"], final_fill=plan["final_fill"]),
            )
            self.plans[orig_idx] = plan
            self.states.append(state)
            self.by_entry.setdefault(entry_idx, []).append(state)
        self.open_states: list[ExitPlan] = []

    def _fill_metadata(self, i: int) -> tuple[float | None, str | None, int]:
        reference_volume, source = reference_volume_and_source(self.rows[i])
        return reference_volume, source, self.volume_caps[i]

    def _record_plan_fill(
        self,
        state: ExitPlan,
        i: int,
        fill: dict[str, Any],
        costs: dict[str, float],
        quantity: int,
        *,
        terminal: bool,
    ) -> None:
        record = None
        if self.payload:
            reference_volume, source, volume_cap = self._fill_metadata(i)
            record = ExitFillInput(
                fill=fill,
                costs=costs,
                aggregate_costs=state.costs,
                quantity=quantity,
                remaining_quantity=state.remaining,
                reference_volume=reference_volume,
                reference_volume_source=source,
                volume_cap=volume_cap,
                terminal=terminal,
            )
        append_exit_fill(state.fill_log, record, i, state.exit_idx)

    def _record_execution(
        self,
        state: ExitPlan,
        i: int,
        quantity: int,
        fill: dict[str, Any],
        *,
        at_open: bool,
    ) -> None:
        plan = self.plans[state.orig_idx]
        state.remaining -= quantity
        plan["events"].append((i, quantity, True))
        plan["closed_quantity"] += quantity
        plan["remaining_quantity"] = state.remaining
        costs: dict[str, float] = {}
        if self.payload:
            _, unit_costs = self.terms.at_fill(fill, i, at_open=at_open)
            costs = scaled_costs(unit_costs, quantity)
            add_costs(state.costs, costs)
        self._record_plan_fill(state, i, fill, costs, quantity, terminal=False)

    def _record_terminal(self, state: ExitPlan, i: int, *, original: bool) -> None:
        trade = state.trade
        plan = self.plans[state.orig_idx]
        quantity = state.remaining
        fill = deepcopy(trade["exit"]) if original else self.terms.execution_fill(i, at_open=False)
        costs: dict[str, float] = {}
        if self.payload and original and not self.funding_only:
            _, unit_costs = self.terms.at_fill(fill, i, at_open=False)
            costs = scaled_costs(unit_costs, quantity)
            add_costs(state.costs, costs)
        plan["events"].append((i, quantity, False))
        plan["remaining_quantity"] = quantity
        if not original:
            plan["liquidity_unfilled"] = quantity
        self._record_plan_fill(state, i, fill, costs, quantity, terminal=True)

    def _regular_exits(self, i: int, capacity: int) -> int:
        row = self.rows[i]
        if not bool(row.get("exit_eligible", True)) or capacity <= 0:
            return capacity
        for state in tuple(self.open_states):
            if state.open_at_end or i < state.exit_idx or capacity <= 0:
                continue
            at_open = self.terms.open_fill
            fill = (
                deepcopy(state.trade["exit"])
                if i == state.exit_idx
                else self.terms.execution_fill(i, at_open=at_open)
            )
            quantity = min(state.remaining, capacity)
            self._record_execution(state, i, quantity, fill, at_open=at_open)
            capacity -= quantity
            if not state.remaining:
                self.open_states.remove(state)
        return capacity

    def _entries(self, i: int, capacity: int) -> int:
        row = self.rows[i]
        for state in self.by_entry.get(i, []):
            self.open_states.append(state)
            cannot_exit = (
                state.open_at_end
                or state.exit_idx != i
                or not bool(row.get("exit_eligible", True))
                or capacity <= 0
            )
            if cannot_exit:
                continue
            quantity = min(state.remaining, capacity)
            self._record_execution(state, i, quantity, deepcopy(state.trade["exit"]), at_open=False)
            capacity -= quantity
            if not state.remaining:
                self.open_states.remove(state)
        return capacity

    def _terminals(self, i: int) -> None:
        for state in tuple(self.open_states):
            original = state.open_at_end and i == state.exit_idx
            liquidity = not state.open_at_end and i == self.last_idx and i >= state.exit_idx
            if original or liquidity:
                self._record_terminal(state, i, original=original)
                self.open_states.remove(state)

    def run(self) -> dict[int, dict[str, Any]]:
        for i in range(len(self.rows)):
            capacity = self.volume_caps[i]
            capacity = self._regular_exits(i, capacity)
            self._entries(i, capacity)
            self._terminals(i)
        for state in self.states:
            plan = self.plans[state.orig_idx]
            plan["delay_bars"] = state.fill_log.delay_bars
            plan["final_fill"] = state.fill_log.final_fill
        return self.plans


def simulate_exit_schedules(
    intent_list: list[dict[str, Any]],
    accepted: list[ScalarAcceptedTrade],
    rows: list[dict[str, Any]],
    terms: _Terms,
    *,
    volume_caps: Sequence[int],
    payload: bool,
    funding_only: bool,
) -> dict[int, dict[str, Any]]:
    """Rebuild deterministic FIFO fills from accepted C quantities."""
    return _ExitScheduleReplay(
        intent_list,
        accepted,
        rows,
        terms,
        volume_caps=volume_caps,
        payload=payload,
        funding_only=funding_only,
    ).run()


def scalar_margin_hurdle(
    acc_tuples: list[ScalarAcceptedTrade],
    plans: dict[int, dict[str, Any]],
    intent_list: list[dict[str, Any]],
    prices: Any,
    date_to_idx: dict[str, int],
    target_idx: int,
) -> float:
    if target_idx < 0:
        return 0.0
    total = 0.0
    for orig_idx, quantity, margin_rub in acc_tuples:
        entry_idx = date_to_idx[intent_list[orig_idx]["entry"]["date"]]
        if target_idx <= entry_idx:
            continue
        residual = quantity
        hurdle = 0.0
        for exit_idx, fill_quantity, _executed in plans[orig_idx]["events"]:
            if exit_idx > target_idx:
                break
            hurdle += (
                margin_rub / quantity * fill_quantity * (prices[exit_idx] / prices[entry_idx] - 1.0)
            )
            residual -= fill_quantity
        if residual:
            hurdle += (
                margin_rub / quantity * residual * (prices[target_idx] / prices[entry_idx] - 1.0)
            )
        total += round(hurdle, 2)
    return total


__all__ = ["ScalarAcceptedTrade", "scalar_margin_hurdle", "simulate_exit_schedules"]
