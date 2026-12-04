"""Causal, maximum-affordable sizing of proof signal intents on one finite account."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from typing import Any, cast

from moex_spread_lab.core._fastcore_loader import load_fastcore
from moex_spread_lab.core.constants import DATE_ISO_LEN, MAX_OPEN_TRADES
from moex_spread_lab.core.margin import margin_metadata
from moex_spread_lab.core.w0 import W0Error, run_id

from .costs import SHORTFALL_TOLERANCE, cost_totals
from .sizing_fast import (
    Terms,
    carry_settlement,
    hydrate_trade,
    maximum_quantity,
    positive,
    size_proof_fast_c,
)
from .volume_cap import reference_volume_and_source, volume_cap_quantity

AUTO_SIZING = "max_affordable"
SIZING_POLICY = "max-affordable-volume-capped.v1"


@dataclass(slots=True)
class _TradeState:
    trade: dict[str, Any]
    sign: int
    mark: float
    margin: float
    exit_reserve: float
    gross: float = 0.0
    funding: float = 0.0


class _Replay:
    def __init__(self, terms: Terms, initial: float, *, metrics_only: bool) -> None:
        self.terms = terms
        self.initial = self.free = self.wealth = initial
        self.posted = self.cumulative = self.peak = self.drawdown = self.topup_hurdle = 0.0
        self.shortfalls = 0
        self.metrics_only = metrics_only
        self.open_trades: list[_TradeState] = []
        self.accepted: list[dict[str, Any]] = []
        self.states: list[_TradeState] = []
        self.rejected: list[dict[str, Any]] = []
        self.ledger: list[dict[str, Any]] = []

    def _move(self, state: _TradeState, end_mark: float, point: float) -> float:
        quantity = state.trade["quantity"]
        change = round(state.sign * (end_mark - state.mark) * point * quantity, 2)
        state.gross += change
        state.mark = end_mark
        return change

    def _exit_cost(self, state: _TradeState, *, at_open: bool) -> float:
        trade = state.trade
        _, costs = self.terms.at_fill(trade["exit"], self.index, at_open=at_open)
        trade["exit"]["costs"] = (
            {}
            if trade.get("open_at_end") and self.carry
            else {key: round(value * trade["quantity"], 2) for key, value in costs.items()}
        )
        total = 0.0
        for value in trade["exit"]["costs"].values():
            total += value
        return total

    def _close(self, state: _TradeState, *, at_open: bool) -> float:
        cost = self._exit_cost(state, at_open=at_open)
        self.events.append(f"EXIT #{state.trade['number']}")
        self.open_trades.remove(state)
        return cost

    def _fill_wealth(self) -> float:
        """Value positive free cash at the day's LQDT close under decision #468."""
        if self.index <= 0 or self.free <= 0:
            return self.wealth
        growth = self.prices[self.index] / self.prices[self.index - 1]
        return self.wealth + self.free * (growth - 1.0)

    def _regular_exits(self) -> tuple[float, float]:
        daily = cost = 0.0
        for state in tuple(self.open_trades):
            trade = state.trade
            if self.row["date"] != trade["exit"]["date"] or trade.get("open_at_end"):
                continue
            if not self.exit_eligible:
                raise W0Error("exit bar is not exit-eligible")
            at_open = self.terms.open_fill
            point = self.terms.fill_point(self.index, at_open=at_open)
            daily += self._move(state, trade["exit"]["spread_fill"], point)
            cost += self._close(state, at_open=at_open)
        return daily, cost

    def _skip_reason(self, available: float, volume_cap: int, capacity: bool) -> str:
        if volume_cap == 0:
            return "Лимит объёма входа: объём свечи недостаточен для одного спреда."
        if capacity:
            return "Достигнут лимит одновременно открытых сделок."
        if available < -SHORTFALL_TOLERANCE:
            return "Свободный капитал отрицателен; новые входы временно заблокированы до восстановления баланса."
        return "Недостаточно средств на один спред, издержки и обязательный резерв."

    def _skip(
        self,
        candidate: dict[str, Any],
        available: float,
        budget: float,
        margin: float,
        volume_cap: int,
        *,
        capacity: bool = False,
    ) -> None:
        if self.metrics_only:
            return
        why = self._skip_reason(available, volume_cap, capacity)
        self.rejected.append(
            {
                "date": self.row["date"],
                "quantity": 0,
                "reason": why,
                "available_capital_rub": round(budget, 2),
                "margin_per_pair_rub": round(margin, 2),
                "volume_cap": volume_cap,
                "signal": candidate.get("signal"),
            }
        )
        self.events.append("SKIP: " + why)

    def _accept(
        self,
        candidate: dict[str, Any],
        margin: float,
        costs: dict[str, float],
        quantity: int,
        budget: float,
        volume: tuple[float | None, str | None, int],
    ) -> tuple[_TradeState, float]:
        reference_volume, volume_source, volume_cap = volume
        candidate.update(
            number=len(self.accepted) + 1,
            quantity=quantity,
            margin_rub=round(margin * quantity, 2),
        )
        scaled_costs = {key: round(value * quantity, 2) for key, value in costs.items()}
        candidate["entry"]["costs"] = scaled_costs
        entry_cost = 0.0
        for value in scaled_costs.values():
            entry_cost += value
        if not self.metrics_only:
            candidate["sizing"] = {
                "mode": AUTO_SIZING,
                "available_capital_rub": round(budget, 2),
                "margin_per_pair_rub": margin,
                "entry_cost_per_pair_rub": sum(costs.values()),
                "reference_volume": reference_volume,
                "reference_volume_source": volume_source,
                "volume_cap": volume_cap,
            }
            candidate["entry"]["margin_rub"] = candidate["margin_rub"]
        state = _TradeState(
            trade=candidate,
            sign=1 if candidate["side"] == "long_spread" else -1,
            mark=candidate["entry"]["spread_fill"],
            margin=candidate["margin_rub"],
            exit_reserve=entry_cost,
        )
        self.accepted.append(candidate)
        self.states.append(state)
        self.open_trades.append(state)
        self.event_peak_margin = max(
            self.event_peak_margin, sum(opened.margin for opened in self.open_trades)
        )
        self.events.append(f"ENTRY #{candidate['number']}")
        return state, entry_cost

    def _try_enter(
        self,
        candidate: dict[str, Any],
        available: float,
        volume: tuple[float | None, str | None, int],
    ) -> tuple[float, float, float]:
        margin, costs = self.terms.at_fill(
            candidate["entry"], self.index, at_open=self.terms.open_fill
        )
        budget = min(self.initial, available) if available > SHORTFALL_TOLERANCE else 0.0
        quantity = min(maximum_quantity(budget, margin, costs), volume[2])
        if not quantity:
            self._skip(candidate, available, budget, margin, volume[2])
            return 0.0, 0.0, available
        if len(self.open_trades) >= MAX_OPEN_TRADES:
            self._skip(candidate, available, budget, margin, volume[2], capacity=True)
            return 0.0, 0.0, available
        state, entry_cost = self._accept(candidate, margin, costs, quantity, budget, volume)
        available -= state.margin + entry_cost + state.exit_reserve
        if candidate["exit"]["date"] != self.row["date"]:
            return 0.0, entry_cost, available
        daily = self._move(state, candidate["exit"]["spread_fill"], self.terms.point(self.index))
        exit_cost = self._close(state, at_open=False)
        available += state.margin + state.exit_reserve + daily - exit_cost
        return daily, entry_cost + exit_cost, available

    def _entries(self, candidates: list[dict[str, Any]], available: float) -> tuple[float, float]:
        if not candidates or not self.entry_eligible:
            return 0.0, 0.0
        cap_percent = float(self.terms.settings.entry_volume_cap_percent)
        reference_volume, source = reference_volume_and_source(self.row)
        volume = (reference_volume, source, volume_cap_quantity(self.row, cap_percent))
        daily = cost = 0.0
        for candidate in candidates:
            increment, fees, available = self._try_enter(candidate, available, volume)
            daily += increment
            cost += fees
        return daily, cost

    def _funding(self) -> tuple[float, int]:
        if not self.row.get("funding_contracts", 0):
            return 0.0, 0
        unit = float(self.row.get("funding_rub") or 0.0)
        total = 0.0
        quantity = 0
        for state in self.open_trades:
            # Unit funding is the cash flow of one long-spread contract. Apply
            # each accepted trade's own side and quantity at the clearing event.
            payment = round(unit * state.sign * state.trade["quantity"], 2)
            state.gross += payment
            state.funding += payment
            total += payment
            quantity += state.trade["quantity"]
        return round(total, 2), quantity

    def _marks_and_terminals(self) -> tuple[float, float]:
        daily = cost = 0.0
        for state in tuple(self.open_trades):
            trade = state.trade
            terminal = bool(trade.get("open_at_end")) and trade["exit"]["date"] == self.row["date"]
            if terminal:
                daily += self._move(
                    state,
                    trade["exit"]["spread_fill"],
                    self.terms.fill_point(self.index, at_open=False),
                )
                cost += self._close(state, at_open=False)
            elif self.eligible:
                daily += self._move(state, self.row["spread"], self.terms.point(self.index))
        return daily, cost

    def _revalue_open_margin(self) -> None:
        if self.eligible or self.entry_eligible:
            unit_margin = self.terms.posted_margin(self.index, 1)
            for state in self.open_trades:
                state.margin = unit_margin * state.trade["quantity"]
        self.posted = 0.0
        for state in self.open_trades:
            self.posted += state.margin
        self.event_peak_margin = max(self.event_peak_margin, self.posted)

    def _update_account(self, fill_wealth: float, daily: float, cost: float) -> bool:
        idx = self.index
        growth = self.prices[idx] / self.prices[idx - 1] if idx else 1.0
        prev_deficit = -self.free if self.free < -SHORTFALL_TOLERANCE else 0.0
        if self.topup_hurdle or prev_deficit:
            self.topup_hurdle = self.topup_hurdle * growth + prev_deficit * (growth - 1.0)
        self.wealth = fill_wealth + daily - cost
        self._revalue_open_margin()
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
        fill_wealth: float,
        daily: float,
        cost: float,
        funding: float,
        funding_q: int,
    ) -> None:
        daily, cost = round(daily, 2), round(cost, 2)
        self.cumulative = round(self.cumulative + daily - cost, 2)
        shortfall = self._update_account(fill_wealth, daily, cost)
        ledger = {
            "date": self.row["date"],
            "cumulative_net_rub": self.cumulative,
            "account_value_rub": self.wealth,
            "cash_shortfall": shortfall,
        }
        ledger["peak_margin_rub"] = self.event_peak_margin
        if self.metrics_only:
            ledger.update(posted_margin_rub=self.posted, free_cash_rub=self.free)
        self.ledger.append(ledger)
        if not self.metrics_only:
            self._full_row(ledger, daily, cost, funding, funding_q)

    def _full_row(
        self,
        ledger: dict[str, Any],
        daily: float,
        cost: float,
        funding: float,
        funding_q: int,
    ) -> None:
        row, day = self.row, self.row["date"]
        quantity = sum(state.trade["quantity"] for state in self.open_trades)
        net_quantity = sum(state.sign * state.trade["quantity"] for state in self.open_trades)
        position = 1 if net_quantity > 0 else -1 if net_quantity < 0 else 0
        payment = funding if row.get("funding_rub") is not None else None
        row.update(quantity=quantity, margin_rub=round(self.posted, 2), funding_rub=payment)
        if "funding_contracts" in row:
            row["funding_contracts"] = funding_q
        ledger.update(
            timestamp=row.get("timestamp", day),
            session_date=row.get("session_date", day[:DATE_ISO_LEN]),
            benchmark_mark_date=row.get("benchmark_mark_date"),
            position=position,
            quantity=quantity,
            gross_quantity=quantity,
            net_quantity=net_quantity,
            open_trades=len(self.open_trades),
            mark_pnl_rub=daily,
            costs_rub=cost,
            funding_rub=payment,
            lqdt_on_margin_rub=None,
            event=" + ".join(self.events) or None,
            posted_margin_rub=self.posted,
            free_cash_rub=self.free,
        )

    def _run_bar(self, candidates: list[dict[str, Any]]) -> None:
        fill_wealth = self._fill_wealth()
        self.event_peak_margin = sum(state.margin for state in self.open_trades)
        exit_daily, exit_cost = self._regular_exits()
        reservations = 0.0
        for state in self.open_trades:
            reservations += state.margin + state.exit_reserve
        available = fill_wealth + exit_daily - exit_cost - reservations
        entry_daily, entry_cost = self._entries(candidates, available)
        funding, funding_q = self._funding()
        mark_daily, terminal_cost = self._marks_and_terminals()
        self._append_row(
            fill_wealth,
            exit_daily + entry_daily + funding + mark_daily,
            exit_cost + entry_cost + terminal_cost,
            funding,
            funding_q,
        )

    def run(self, proof: dict[str, Any], marks: dict[str, float]) -> None:
        self.carry = carry_settlement(proof)
        self.prices = [positive(marks[row["date"]], "отметка LQDT") for row in self.terms.rows]
        by_day: dict[str, list[dict[str, Any]]] = {}
        for trade in proof["trades"]:
            by_day.setdefault(trade["entry"]["date"], []).append(trade)
        for index, row in enumerate(self.terms.rows):
            self.index, self.row = index, row
            # Turnover constrains only new size via the accounting volume cap.
            # Priced rows still mark/fund open trades and exits need only their
            # explicit quote-causality flag.
            self.eligible = bool(self.row.get("mark_eligible", True))
            self.entry_eligible = bool(self.row.get("entry_eligible", True))
            self.exit_eligible = bool(self.row.get("exit_eligible", True))
            self.events: list[str] = []
            self._run_bar(by_day.get(self.row["date"], []))
        for state in self.states:
            trade = state.trade
            trade["gross_rub"] = round(state.gross, 2)
            hydrate_trade(
                trade,
                marks,
                funding=None if self.metrics_only else round(state.funding, 2),
                native=self.terms.native,
            )
        proof.update(trades=self.accepted, ledger=self.ledger)

    def report(self, proof: dict[str, Any], unit_id: str) -> None:
        terms, trades, initial = self.terms, self.accepted, self.initial
        settings = terms.settings
        selection = proof["selection"]
        selection.update(
            quantity=None, slippage_ticks=settings.slippage_ticks, initial_capital_rub=initial
        )
        strategy = selection["strategy"]
        if terms.native and strategy in {"zscore_mean_reversion", "convergence_to_ruonia"}:
            editable = (
                {"entry_z", "exit_z", "window"}
                if strategy == "zscore_mean_reversion"
                else {"threshold_pp"}
            )
            parameters = selection["parameters"]
            selection["strategy_conventions"] = {
                key: value for key, value in parameters.items() if key not in editable
            }
            selection["parameters"] = {
                key: value for key, value in parameters.items() if key in editable
            }
        proof["skipped_entries"] = self.rejected
        proof["sizing"].update(
            **margin_metadata(),
            policy=SIZING_POLICY,
            mode=AUTO_SIZING,
            entry_capital_ceiling_rub=initial,
            entry_volume_cap_percent=settings.entry_volume_cap_percent,
            reference_volume_rule="max(native,min(near,far)); complete-leg-pair-required",
            exit_cost_reserve="entry_priced_one_side",
            additional_funding_rub=0,
        )
        closed = [trade for trade in trades if not trade.get("open_at_end")]
        gross, costs, hurdle = (
            round(sum(trade[key] for trade in trades), 2)
            for key in ("gross_rub", "costs_rub", "lqdt_on_margin_rub")
        )
        quantities = [trade["quantity"] for trade in trades]
        for component in ("gross", "costs", "net"):
            proof["summary"].pop(f"displayed_trade_{component}_rounding_delta_rub", None)
        proof["summary"].update(
            trades=len(trades),
            closed_trades=len(closed),
            open_positions=len(trades) - len(closed),
            winners=sum(trade["net_rub"] > 0 for trade in closed),
            gross_rub=gross,
            costs_rub=costs,
            net_rub=round(gross - costs, 2),
            cost_totals=cost_totals(trades),
            lqdt_on_margin_rub=hurdle,
            excess_over_lqdt_rub=round(gross - costs - hurdle - self.topup_hurdle, 2),
            max_excess_drawdown_rub=round(self.drawdown, 2),
            ledger_reconciliation_rub=round(gross - costs - self.cumulative, 2),
            skipped_entries=len(self.rejected),
            min_quantity=min(quantities, default=0),
            max_quantity=max(quantities, default=0),
            cash_shortfall_rows=self.shortfalls,
        )
        if terms.native:
            proof["summary"]["fx_point_value_drift_rub"] = round(
                sum(
                    trade["gross_rub"] - trade.get("gross_rub_static", trade["gross_rub"])
                    for trade in trades
                ),
                2,
            )
        proof["notes"].extend(
            [
                f"Размер каждого входа — максимум целых спредов при положительном свободном капитале (не выше исходного лимита {initial:,.2f} ₽ из общих настроек); открытые позиции удерживаются и закрываются даже при отрицательном свободном капитале, а новые входы возобновляются после восстановления баланса.",
                "Размер покрывает ГО, комиссию и проскальзывание входа плюс отдельный резерв выхода по ценам входа.",
                "Каждый вход дополнительно ограничен долей объёма своей свечи исполнения; пропуски записаны отдельно, а новая попытка требует следующего входного сигнала стратегии.",
            ]
        )
        proof["run_id"] = run_id(
            {
                "unit_intents": unit_id,
                "sizing": proof["sizing"],
                "settings": settings.metadata(),
                "trades": trades,
                "ledger": self.ledger,
                "skipped_entries": self.rejected,
            }
        )


def _working_copy(unit: dict[str, Any], *, metrics_only: bool, copy_unit: bool) -> dict[str, Any]:
    """`copy_unit` must hold for the metrics-only path too: both engines write into trades."""
    if not copy_unit:
        return unit
    if not metrics_only:
        return deepcopy(unit)
    return {
        **unit,
        "selection": dict(unit["selection"]),
        "trades": deepcopy(unit.get("trades") or []),
    }


def _require_executable_exits(proof: dict[str, Any]) -> None:
    """A planned exit must fall on a row the strategy can actually trade out of."""
    series = cast(list[dict[str, Any]], proof.get("series") or [])
    trades = cast(list[dict[str, Any]], proof.get("trades") or [])
    rows = {row["date"]: row for row in series}
    for trade in trades:
        if trade.get("open_at_end"):
            continue
        exit_date = trade["exit"]["date"]
        row = rows.get(exit_date)
        if row is None:
            raise W0Error(f"Плановая дата выхода {exit_date} отсутствует в окне расчёта.")
        if not bool(row.get("exit_eligible", True)):
            raise W0Error(
                f"Плановая дата выхода {exit_date} не исполнима (exit_eligible=False); "
                "перенесите выход на исполнимый день."
            )


def _require_lqdt_marks(proof: dict[str, Any], marks: dict[str, float]) -> None:
    """Every dated side needs a mark, otherwise the carry overlay cannot be priced."""
    trades = cast(list[dict[str, Any]], proof.get("trades") or [])
    for trade in trades:
        for side in ("entry", "exit"):
            date = trade[side]["date"]
            if date not in marks:
                raise W0Error(f"Нет отметки ЛКДТ на дату {date} для расчёта надбавки на ГО.")


def size_proof(
    unit: dict[str, Any],
    marks: dict[str, float],
    settings: Any,
    contracts: dict[str, Any],
    *,
    metrics_only: bool = False,
    copy_unit: bool = True,
    _scan_cache: dict[Any, Any] | None = None,
    _scan_key: Any = None,
    scalar_summary: tuple[str, str] | None = None,
) -> dict[str, Any]:
    """Replay independent signal intents; all account observations are prefix-causal."""
    initial = positive(settings.initial_capital_rub, "начальный капитал")
    proof = _working_copy(unit, metrics_only=metrics_only, copy_unit=copy_unit)
    _require_executable_exits(proof)
    _require_lqdt_marks(proof, marks)
    terms = Terms(proof, contracts, settings)
    state = None
    fc = load_fastcore() if metrics_only else None
    if fc is None or not size_proof_fast_c(
        fc,
        proof,
        terms,
        marks,
        initial,
        scan_cache_pair=(_scan_cache, _scan_key),
        scalar_summary=scalar_summary,
    ):
        state = _Replay(terms, initial, metrics_only=metrics_only)
        state.run(proof, marks)
    proof["selection"]["sizing"] = AUTO_SIZING
    proof["initial_capital_rub"] = initial
    proof["sizing"] = {"initial_capital_rub": initial}
    if state is not None and not metrics_only:
        state.report(proof, unit["run_id"])
    return proof


__all__ = [
    "AUTO_SIZING",
    "SIZING_POLICY",
    "maximum_quantity",
    "size_proof",
]
