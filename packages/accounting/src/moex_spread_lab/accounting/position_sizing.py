"""Causal, maximum-affordable sizing of proof signal intents on one finite account."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from moex_spread_lab.core._fastcore_loader import load_fastcore
from moex_spread_lab.core.constants import MAX_OPEN_TRADES, SHORTFALL_TOLERANCE

from .exit_execution import (
    ExitFillInput,
    ExitFillLog,
    TradeState,
    add_costs,
    append_exit_fill,
    remaining_reserve,
    scaled_costs,
    total_cost,
)
from .replay_context import (
    BarContext,
    BarUsage,
    LedgerRow,
    MetricsRecorder,
    ReplayRecorder,
    RichRecorder,
    SkipRequest,
)
from .rounding import round2
from .sizing_fast import Terms, carry_settlement, maximum_quantity, positive, size_proof_fast_c
from .sizing_report import AUTO_SIZING, SIZING_POLICY
from .sizing_validation import require_executable_exits, require_lqdt_marks, working_copy
from .volume_cap import reference_volume_and_source, volume_cap_quantity


@dataclass(frozen=True, slots=True, kw_only=True)
class SizingOptions:
    metrics_only: bool = False
    copy_unit: bool = True
    scan_cache: dict[Any, tuple[Any, ...]] | None = None
    scan_key: Any = None
    scalar_summary: tuple[str, str] | None = None


class _Replay:
    def __init__(self, terms: Terms, initial: float, *, recorder: ReplayRecorder) -> None:
        self.terms = terms
        self.recorder = recorder
        self.initial = self.free = self.wealth = initial
        self.posted = self.cumulative = self.peak = self.drawdown = self.topup_hurdle = 0.0
        self.shortfalls = 0
        self.open_trades: list[TradeState] = []
        self.accepted: list[dict[str, Any]] = []
        self.states: list[TradeState] = []
        self.rejected: list[dict[str, Any]] = []
        self.ledger: list[dict[str, Any]] = []
        self.carry = False
        self.prices: list[float] = []
        self.date_to_index: dict[str, int] = {}
        self.last_index = -1

    def _move(self, state: TradeState, end_mark: float, point: float) -> float:
        change = round2(state.sign * (end_mark - state.mark) * point * state.remaining)
        state.gross += change
        static_point = self.terms.reference_point if self.terms.native else point
        state.gross_static += round2(
            state.sign * (end_mark - state.mark) * static_point * state.remaining
        )
        state.mark = end_mark
        return change

    def _record_fill(
        self,
        bar: BarContext,
        state: TradeState,
        fill: dict[str, Any],
        costs: dict[str, float],
        quantity: int,
        *,
        terminal: bool,
    ) -> None:
        append_exit_fill(
            state.fill_log,
            ExitFillInput(
                fill=fill,
                costs=costs,
                aggregate_costs=state.exit_costs,
                quantity=quantity,
                remaining_quantity=state.remaining,
                reference_volume=bar.reference_volume,
                reference_volume_source=bar.volume_source,
                volume_cap=bar.volume_cap,
                terminal=terminal,
            ),
            bar.index,
            state.planned_exit_index,
        )
        state.trade["exit_liquidity_delay_bars"] = state.fill_log.delay_bars
        state.trade["exit"] = state.fill_log.final_fill

    def _record_exit(
        self,
        bar: BarContext,
        state: TradeState,
        fill: dict[str, Any],
        quantity: int,
        *,
        at_open: bool,
    ) -> float:
        trade = state.trade
        old_remaining = state.remaining
        _, unit_costs = self.terms.at_fill(fill, bar.index, at_open=at_open)
        costs = scaled_costs(unit_costs, quantity)
        add_costs(state.exit_costs, costs)
        state.remaining -= quantity
        state.margin *= state.remaining / old_remaining
        state.exit_reserve = remaining_reserve(state.entry_unit_costs, state.remaining)
        delayed = bar.index > state.planned_exit_index
        partial = state.remaining > 0
        state.had_partial_or_delayed_exit |= partial or delayed
        prior_executions = len(trade["exit_fills"])
        self._record_fill(bar, state, fill, costs, quantity, terminal=False)
        trade["closed_quantity"] += quantity
        trade["remaining_quantity"] = state.remaining
        if partial:
            bar.events.append(f"PARTIAL EXIT #{trade['number']}: {quantity}")
        elif prior_executions or delayed:
            bar.events.append(f"FINAL EXIT #{trade['number']}: {quantity}")
        else:
            bar.events.append(f"EXIT #{trade['number']}")
        bar.usage.exit_contracts += quantity
        bar.usage.exit_volume_remaining -= quantity
        if not state.remaining:
            self.open_trades.remove(state)
        return total_cost(costs)

    def _fill_wealth(self, bar: BarContext) -> float:
        """Value positive free cash at the day's LQDT close under decision #468."""
        if bar.index <= 0 or self.free <= 0:
            return self.wealth
        growth = self.prices[bar.index] / self.prices[bar.index - 1]
        return self.wealth + self.free * (growth - 1.0)

    def _regular_exits(self, bar: BarContext) -> tuple[float, float]:
        daily = cost = 0.0
        if not bar.exit_eligible or bar.usage.exit_volume_remaining <= 0:
            return daily, cost
        for state in tuple(self.open_trades):
            if (
                state.original_open_at_end
                or bar.index < state.planned_exit_index
                or bar.usage.exit_volume_remaining <= 0
            ):
                continue
            at_open = self.terms.open_fill
            fill = (
                deepcopy(state.trade["planned_exit"])
                if bar.index == state.planned_exit_index
                else self.terms.execution_fill(bar.index, at_open=at_open)
            )
            point = self.terms.fill_point(bar.index, at_open=at_open)
            daily += self._move(state, fill["spread_fill"], point)
            quantity = min(state.remaining, bar.usage.exit_volume_remaining)
            cost += self._record_exit(bar, state, fill, quantity, at_open=at_open)
        return daily, cost

    def _skip(
        self,
        bar: BarContext,
        candidate: dict[str, Any],
        available: float,
        budget: float,
        margin: float,
        *,
        capacity: bool = False,
    ) -> None:
        self.recorder.skip(
            self,
            bar,
            SkipRequest(candidate, available, budget, margin, capacity),
        )

    def _accept(
        self,
        bar: BarContext,
        candidate: dict[str, Any],
        margin: float,
        costs: dict[str, float],
        quantity: int,
        budget: float,
    ) -> tuple[TradeState, float]:
        planned_exit = deepcopy(candidate["exit"])
        original_open_at_end = bool(candidate.get("open_at_end"))
        candidate.update(
            number=len(self.accepted) + 1,
            quantity=quantity,
            margin_rub=round2(margin * quantity),
            planned_exit=planned_exit,
            exit_fills=[],
            closed_quantity=0,
            remaining_quantity=quantity,
            exit_liquidity_delay_bars=0,
        )
        entry_costs = scaled_costs(costs, quantity)
        candidate["entry"]["costs"] = entry_costs
        entry_cost = total_cost(entry_costs)
        self.recorder.accept(candidate, bar, margin, costs, budget)
        state = TradeState(
            trade=candidate,
            sign=1 if candidate["side"] == "long_spread" else -1,
            mark=candidate["entry"]["spread_fill"],
            margin=candidate["margin_rub"],
            exit_reserve=entry_cost,
            remaining=quantity,
            planned_exit_index=self.date_to_index[planned_exit["date"]],
            original_open_at_end=original_open_at_end,
            entry_unit_costs=dict(costs),
            fill_log=ExitFillLog(fills=candidate["exit_fills"], final_fill=candidate["exit"]),
        )
        self.accepted.append(candidate)
        self.states.append(state)
        self.open_trades.append(state)
        bar.usage.event_peak_margin = max(
            bar.usage.event_peak_margin, sum(opened.margin for opened in self.open_trades)
        )
        bar.events.append(f"ENTRY #{candidate['number']}")
        bar.usage.entry_contracts += quantity
        return state, entry_cost

    def _try_enter(
        self,
        bar: BarContext,
        candidate: dict[str, Any],
        available: float,
    ) -> tuple[float, float, float]:
        margin, costs = self.terms.at_fill(
            candidate["entry"], bar.index, at_open=self.terms.open_fill
        )
        budget = min(self.initial, available) if available > SHORTFALL_TOLERANCE else 0.0
        quantity = min(maximum_quantity(budget, margin, costs), bar.volume_cap)
        if not quantity:
            self._skip(bar, candidate, available, budget, margin)
            return 0.0, 0.0, available
        if len(self.open_trades) >= MAX_OPEN_TRADES:
            self._skip(bar, candidate, available, budget, margin, capacity=True)
            return 0.0, 0.0, available
        state, entry_cost = self._accept(bar, candidate, margin, costs, quantity, budget)
        available -= state.margin + entry_cost + state.exit_reserve
        if state.planned_exit_index != bar.index:
            return 0.0, entry_cost, available
        if not bar.exit_eligible or bar.usage.exit_volume_remaining <= 0:
            return 0.0, entry_cost, available
        old_reservations = state.margin + state.exit_reserve
        fill = deepcopy(state.trade["planned_exit"])
        daily = self._move(state, fill["spread_fill"], self.terms.point(bar.index))
        exit_cost = self._record_exit(
            bar, state, fill, min(state.remaining, bar.usage.exit_volume_remaining), at_open=False
        )
        new_reservations = state.margin + state.exit_reserve if state.remaining else 0.0
        available += old_reservations - new_reservations + daily - exit_cost
        return daily, entry_cost + exit_cost, available

    def _entries(
        self, bar: BarContext, candidates: list[dict[str, Any]], available: float
    ) -> tuple[float, float]:
        if not candidates or not bar.entry_eligible:
            return 0.0, 0.0
        daily = cost = 0.0
        for candidate in candidates:
            increment, fees, available = self._try_enter(bar, candidate, available)
            daily += increment
            cost += fees
        return daily, cost

    def _funding(self, bar: BarContext) -> tuple[float, int]:
        if not bar.row.get("funding_contracts", 0):
            return 0.0, 0
        unit = float(bar.row.get("funding_rub") or 0.0)
        total = 0.0
        quantity = 0
        for state in self.open_trades:
            # Unit funding is the cash flow of one long-spread contract. Apply
            # each accepted trade's own side and still-open quantity at clearing.
            payment = round2(unit * state.sign * state.remaining)
            state.gross += payment
            state.gross_static += payment
            state.funding += payment
            total += payment
            quantity += state.remaining
        return round2(total), quantity

    def _terminal_mark(self, bar: BarContext, state: TradeState) -> tuple[float, float]:
        trade = state.trade
        original_terminal = state.original_open_at_end
        fill = (
            deepcopy(trade["planned_exit"])
            if original_terminal
            else self.terms.execution_fill(bar.index, at_open=False)
        )
        daily = self._move(
            state, fill["spread_fill"], self.terms.fill_point(bar.index, at_open=False)
        )
        costs: dict[str, float] = {}
        if original_terminal and not self.carry:
            _, unit_costs = self.terms.at_fill(fill, bar.index, at_open=False)
            costs = scaled_costs(unit_costs, state.remaining)
            add_costs(state.exit_costs, costs)
        self._record_fill(bar, state, fill, costs, state.remaining, terminal=True)
        trade["open_at_end"] = True
        trade["remaining_quantity"] = state.remaining
        if not original_terminal:
            state.had_partial_or_delayed_exit = True
            trade["liquidity_unfilled_quantity"] = state.remaining
        bar.events.append(f"TERMINAL MARK #{trade['number']}: {state.remaining}")
        self.open_trades.remove(state)
        return daily, total_cost(costs)

    def _marks_and_terminals(self, bar: BarContext) -> tuple[float, float]:
        daily = cost = 0.0
        for state in tuple(self.open_trades):
            original_terminal = state.original_open_at_end and bar.index == state.planned_exit_index
            liquidity_terminal = (
                not state.original_open_at_end
                and bar.index == self.last_index
                and bar.index >= state.planned_exit_index
            )
            if original_terminal or liquidity_terminal:
                increment, fees = self._terminal_mark(bar, state)
                daily += increment
                cost += fees
            elif bar.eligible:
                daily += self._move(state, bar.row["spread"], self.terms.point(bar.index))
        return daily, cost

    def _revalue_open_margin(self, bar: BarContext) -> None:
        if bar.eligible or bar.entry_eligible:
            unit_margin = self.terms.posted_margin(bar.index, 1)
            for state in self.open_trades:
                state.margin = unit_margin * state.remaining
        self.posted = 0.0
        for state in self.open_trades:
            self.posted += state.margin
        bar.usage.event_peak_margin = max(bar.usage.event_peak_margin, self.posted)

    def _update_account(
        self, bar: BarContext, fill_wealth: float, daily: float, cost: float
    ) -> bool:
        idx = bar.index
        growth = self.prices[idx] / self.prices[idx - 1] if idx else 1.0
        prev_deficit = -self.free if self.free < -SHORTFALL_TOLERANCE else 0.0
        if self.topup_hurdle or prev_deficit:
            self.topup_hurdle = self.topup_hurdle * growth + prev_deficit * (growth - 1.0)
        self.wealth = fill_wealth + daily - cost
        self._revalue_open_margin(bar)
        self.free = self.wealth - self.posted
        shortfall = self.free < -SHORTFALL_TOLERANCE
        self.shortfalls += int(shortfall)
        excess = self.wealth - self.initial * self.prices[idx] / self.prices[0]
        excess -= self.topup_hurdle
        self.peak = max(self.peak, excess)
        self.drawdown = max(self.drawdown, self.peak - excess)
        return shortfall

    def _append_row(
        self,
        bar: BarContext,
        fill_wealth: float,
        daily: float,
        cost: float,
        funding: float,
        funding_q: int,
    ) -> None:
        daily, cost = round2(daily), round2(cost)
        self.cumulative = round2(self.cumulative + daily - cost)
        shortfall = self._update_account(bar, fill_wealth, daily, cost)
        ledger = {
            "date": bar.row["date"],
            "cumulative_net_rub": self.cumulative,
            "account_value_rub": self.wealth,
            "cash_shortfall": shortfall,
            "peak_margin_rub": bar.usage.event_peak_margin,
        }
        self.ledger.append(ledger)
        self.recorder.append_row(self, LedgerRow(bar, ledger, daily, cost, funding, funding_q))

    def _run_bar(self, bar: BarContext, candidates: list[dict[str, Any]]) -> None:
        fill_wealth = self._fill_wealth(bar)
        exit_daily, exit_cost = self._regular_exits(bar)
        reservations = 0.0
        for state in self.open_trades:
            reservations += state.margin + state.exit_reserve
        available = fill_wealth + exit_daily - exit_cost - reservations
        entry_daily, entry_cost = self._entries(bar, candidates, available)
        funding, funding_q = self._funding(bar)
        mark_daily, terminal_cost = self._marks_and_terminals(bar)
        self._append_row(
            bar,
            fill_wealth,
            exit_daily + entry_daily + funding + mark_daily,
            exit_cost + entry_cost + terminal_cost,
            funding,
            funding_q,
        )

    def run(self, proof: dict[str, Any], marks: dict[str, float]) -> None:
        self.carry = carry_settlement(proof)
        self.prices = [positive(marks[row["date"]], "отметка LQDT") for row in self.terms.rows]
        self.date_to_index = {row["date"]: index for index, row in enumerate(self.terms.rows)}
        self.last_index = len(self.terms.rows) - 1
        by_day: dict[str, list[dict[str, Any]]] = {}
        for trade in proof["trades"]:
            by_day.setdefault(trade["entry"]["date"], []).append(trade)
        for index, row in enumerate(self.terms.rows):
            cap_percent = float(self.terms.settings.entry_volume_cap_percent)
            reference_volume, volume_source = reference_volume_and_source(row)
            volume_cap = volume_cap_quantity(row, cap_percent)
            context = BarContext(
                index=index,
                row=row,
                eligible=bool(row.get("mark_eligible", True)),
                entry_eligible=bool(row.get("entry_eligible", True)),
                exit_eligible=bool(row.get("exit_eligible", True)),
                reference_volume=reference_volume,
                volume_source=volume_source,
                volume_cap=volume_cap,
                events=[],
                usage=BarUsage(
                    exit_volume_remaining=volume_cap,
                    event_peak_margin=sum(state.margin for state in self.open_trades),
                ),
            )
            # Exits share one FIFO pool; entries keep the per-signal cap contract.
            self._run_bar(context, by_day.get(row["date"], []))
        for state in self.states:
            trade = state.trade
            trade["gross_rub"] = round2(state.gross)
            if self.terms.native:
                trade["gross_rub_static"] = round2(state.gross_static)
                trade["_gross_static_scaled"] = True
            self.recorder.finish_trade(state, marks, self.terms.native)
        proof.update(trades=self.accepted, ledger=self.ledger)


def _resolve_sizing_options(
    options: SizingOptions | None, legacy_options: dict[str, Any]
) -> SizingOptions:
    if options is not None:
        if legacy_options:
            raise TypeError("pass replay settings through options or legacy keywords, not both")
        return options
    supported = {"metrics_only", "copy_unit", "_scan_cache", "_scan_key", "scalar_summary"}
    unexpected = legacy_options.keys() - supported
    if unexpected:
        raise TypeError(f"unexpected sizing option: {sorted(unexpected)[0]}")
    return SizingOptions(
        metrics_only=legacy_options.get("metrics_only", False),
        copy_unit=legacy_options.get("copy_unit", True),
        scan_cache=legacy_options.get("_scan_cache"),
        scan_key=legacy_options.get("_scan_key"),
        scalar_summary=legacy_options.get("scalar_summary"),
    )


def size_proof(
    unit: dict[str, Any],
    marks: dict[str, float],
    settings: Any,
    contracts: dict[str, Any],
    *,
    options: SizingOptions | None = None,
    **legacy_options: Any,
) -> dict[str, Any]:
    """Replay independent signal intents; all account observations are prefix-causal."""
    options = _resolve_sizing_options(options, legacy_options)
    initial = positive(settings.initial_capital_rub, "начальный капитал")
    proof = working_copy(unit, metrics_only=options.metrics_only, copy_unit=options.copy_unit)
    require_executable_exits(proof)
    require_lqdt_marks(proof, marks)
    terms = Terms(proof, contracts, settings)
    recorder: ReplayRecorder = MetricsRecorder() if options.metrics_only else RichRecorder()
    state = None
    fc = load_fastcore() if options.metrics_only else None
    if fc is None or not size_proof_fast_c(
        fc,
        proof,
        terms,
        marks,
        initial,
        scan_cache_pair=(options.scan_cache, options.scan_key),
        scalar_summary=options.scalar_summary,
    ):
        state = _Replay(terms, initial, recorder=recorder)
        state.run(proof, marks)
    proof["selection"]["sizing"] = AUTO_SIZING
    proof["initial_capital_rub"] = initial
    proof["sizing"] = {"initial_capital_rub": initial}
    if state is not None:
        recorder.report(state, proof, unit)
    return proof


__all__ = [
    "AUTO_SIZING",
    "SIZING_POLICY",
    "SizingOptions",
    "maximum_quantity",
    "size_proof",
]
