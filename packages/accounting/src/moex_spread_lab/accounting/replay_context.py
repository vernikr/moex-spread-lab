"""Per-bar accounting context and replay output strategies."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, NamedTuple, Protocol

from moex_spread_lab.core.constants import DATE_ISO_LEN, SHORTFALL_TOLERANCE

from .exit_execution import TradeState
from .rounding import round2
from .sizing_fast import hydrate_trade
from .sizing_report import AUTO_SIZING, ReplayReport, report_replay


@dataclass(slots=True)
class BarUsage:
    exit_volume_remaining: int
    entry_contracts: int = 0
    exit_contracts: int = 0
    event_peak_margin: float = 0.0


@dataclass(frozen=True, slots=True)
class BarContext:
    index: int
    row: dict[str, Any]
    eligible: bool
    entry_eligible: bool
    exit_eligible: bool
    reference_volume: float | None
    volume_source: str | None
    volume_cap: int
    events: list[str]
    usage: BarUsage


class SkipRequest(NamedTuple):
    candidate: dict[str, Any]
    available: float
    budget: float
    margin: float
    capacity: bool


class LedgerRow(NamedTuple):
    context: BarContext
    ledger: dict[str, Any]
    daily: float
    cost: float
    funding: float
    funding_q: int


class ReplayRowSource(Protocol):
    open_trades: list[TradeState]
    rejected: list[dict[str, Any]]
    posted: float
    free: float


class ReplayRecorder(Protocol):
    def skip(self, replay: ReplayRowSource, context: BarContext, request: SkipRequest) -> None: ...

    def accept(
        self,
        candidate: dict[str, Any],
        context: BarContext,
        margin: float,
        costs: dict[str, float],
        budget: float,
    ) -> None: ...

    def append_row(self, replay: ReplayRowSource, result: LedgerRow) -> None: ...

    def finish_trade(self, state: TradeState, marks: dict[str, float], native: bool) -> None: ...

    def report(self, state: ReplayReport, proof: dict[str, Any], unit: dict[str, Any]) -> None: ...


def _skip_reason(available: float, volume_cap: int, capacity: bool) -> str:
    if volume_cap == 0:
        return "Лимит объёма исполнения: доступная доля свечи исчерпана."
    if capacity:
        return "Достигнут лимит одновременно открытых сделок."
    if available < -SHORTFALL_TOLERANCE:
        return "Свободный капитал отрицателен; новые входы временно заблокированы до восстановления баланса."
    return "Недостаточно средств на один спред, издержки и обязательный резерв."


class RichRecorder:
    def skip(self, replay: ReplayRowSource, context: BarContext, request: SkipRequest) -> None:
        why = _skip_reason(request.available, context.volume_cap, request.capacity)
        replay.rejected.append(
            {
                "date": context.row["date"],
                "quantity": 0,
                "reason": why,
                "available_capital_rub": round2(request.budget),
                "margin_per_pair_rub": round2(request.margin),
                "volume_cap": context.volume_cap,
                "signal": request.candidate.get("signal"),
            }
        )
        context.events.append("SKIP: " + why)

    def accept(
        self,
        candidate: dict[str, Any],
        context: BarContext,
        margin: float,
        costs: dict[str, float],
        budget: float,
    ) -> None:
        candidate["sizing"] = {
            "mode": AUTO_SIZING,
            "available_capital_rub": round2(budget),
            "margin_per_pair_rub": margin,
            "entry_cost_per_pair_rub": sum(costs.values()),
            "reference_volume": context.reference_volume,
            "reference_volume_source": context.volume_source,
            "volume_cap": context.volume_cap,
        }
        candidate["entry"]["margin_rub"] = candidate["margin_rub"]

    def append_row(self, replay: ReplayRowSource, result: LedgerRow) -> None:
        context, ledger = result.context, result.ledger
        row, day = context.row, context.row["date"]
        quantity = sum(state.remaining for state in replay.open_trades)
        net_quantity = sum(state.sign * state.remaining for state in replay.open_trades)
        position = 1 if net_quantity > 0 else -1 if net_quantity < 0 else 0
        payment = result.funding if row.get("funding_rub") is not None else None
        row.update(quantity=quantity, margin_rub=round2(replay.posted), funding_rub=payment)
        if "funding_contracts" in row:
            row["funding_contracts"] = result.funding_q
        ledger.update(
            timestamp=row.get("timestamp", day),
            session_date=row.get("session_date", day[:DATE_ISO_LEN]),
            benchmark_mark_date=row.get("benchmark_mark_date"),
            position=position,
            quantity=quantity,
            gross_quantity=quantity,
            net_quantity=net_quantity,
            open_trades=len(replay.open_trades),
            reference_volume=context.reference_volume,
            reference_volume_source=context.volume_source,
            volume_cap=context.volume_cap,
            entry_contracts=context.usage.entry_contracts,
            exit_contracts=context.usage.exit_contracts,
            unused_exit_volume_capacity=context.usage.exit_volume_remaining,
            mark_pnl_rub=result.daily,
            costs_rub=result.cost,
            funding_rub=payment,
            lqdt_on_margin_rub=None,
            event=" + ".join(context.events) or None,
            posted_margin_rub=replay.posted,
            free_cash_rub=replay.free,
        )

    def finish_trade(self, state: TradeState, marks: dict[str, float], native: bool) -> None:
        hydrate_trade(state.trade, marks, funding=round2(state.funding), native=native)

    def report(self, state: ReplayReport, proof: dict[str, Any], unit: dict[str, Any]) -> None:
        report_replay(state, proof, unit["run_id"])


class MetricsRecorder:
    def skip(self, replay: ReplayRowSource, context: BarContext, request: SkipRequest) -> None:
        pass

    def accept(
        self,
        candidate: dict[str, Any],
        context: BarContext,
        margin: float,
        costs: dict[str, float],
        budget: float,
    ) -> None:
        pass

    def append_row(self, replay: ReplayRowSource, result: LedgerRow) -> None:
        result.ledger.update(posted_margin_rub=replay.posted, free_cash_rub=replay.free)

    def finish_trade(self, state: TradeState, marks: dict[str, float], native: bool) -> None:
        hydrate_trade(state.trade, marks, funding=None, native=native)

    def report(self, state: ReplayReport, proof: dict[str, Any], unit: dict[str, Any]) -> None:
        pass


__all__ = [
    "BarContext",
    "BarUsage",
    "LedgerRow",
    "MetricsRecorder",
    "ReplayRecorder",
    "RichRecorder",
    "SkipRequest",
]
