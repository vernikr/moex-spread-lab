"""Causal, maximum-affordable sizing of proof signal intents on one finite account."""

from __future__ import annotations

from copy import deepcopy
from typing import Any, cast

from moex_spread_lab.core._fastcore_loader import load_fastcore
from moex_spread_lab.core.constants import (
    DATE_ISO_LEN,
)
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
from .volume_cap import volume_cap_quantity

AUTO_SIZING = "max_affordable"
SIZING_POLICY = "max-affordable-volume-capped.v1"


class _Replay:
    def __init__(self, terms: Terms, initial: float, *, metrics_only: bool) -> None:
        self.terms = terms
        self.initial = self.free = self.wealth = initial
        self.posted = self.cumulative = self.peak = self.drawdown = self.topup_hurdle = 0.0
        self.shortfalls = 0
        self.metrics_only = metrics_only
        self.open_trades: list[dict[str, Any]] = []
        self.accepted: list[dict[str, Any]] = []
        self.rejected: list[dict[str, Any]] = []
        self.ledger: list[dict[str, Any]] = []

    def move(self, trade: dict[str, Any], end_mark: float, point: float) -> float:
        change = round(trade["_sign"] * (end_mark - trade["_mark"]) * point * trade["quantity"], 2)
        trade["_gross"] += change
        trade["_mark"] = end_mark
        return change

    def close(self, trade: dict[str, Any], *, at_open: bool) -> float:
        _, costs = self.terms.at_fill(trade["exit"], self.index, at_open=at_open)
        trade["exit"]["costs"] = (
            {}
            if trade.get("open_at_end") and self.carry
            else {key: round(value * trade["quantity"], 2) for key, value in costs.items()}
        )
        self.events.append(f"EXIT #{trade['number']}")
        if trade in self.open_trades:
            self.open_trades.remove(trade)
        return sum(trade["exit"]["costs"].values())

    def _fill_wealth(self, base: float) -> float:
        """Money available at this bar's fill: free cash at this day's LQDT close mark.

        Every fill family, next_open included, sizes against the settled free
        cash grown by the day's LQDT move (#468, owner decision). For next_open
        that close is not yet published at the fill — a formal look-ahead the
        owner accepts because LQDT barely moves within a day (decisions.md).
        Growth is still booked once, in append_row(). Posted margin stays
        nominal: it is not invested in LQDT (A-11), and a negative free balance
        never accrues growth.
        """
        if self.index <= 0 or self.free <= 0:
            return base
        return base + self.free * (self.prices[self.index] / self.prices[self.index - 1] - 1.0)

    def exit(self) -> tuple[float, float, float, list[dict[str, Any]]]:
        fill_wealth = self._fill_wealth(self.wealth)
        daily = cost = 0.0
        exited: list[dict[str, Any]] = []
        for trade in list(self.open_trades):
            exiting = self.row["date"] == trade["exit"]["date"]
            if exiting and not self.exit_eligible and not trade.get("open_at_end"):
                raise W0Error("exit bar is not exit-eligible")
            should_exit = exiting and (self.exit_eligible or bool(trade.get("open_at_end")))
            if not should_exit:
                if not (self.eligible and not exiting):
                    continue
                at_open = False
                point = self.terms.point(self.index)
                end_mark = self.row["spread"]
            else:
                at_open = self.terms.open_fill and not trade.get("open_at_end")
                point = self.terms.fill_point(self.index, at_open=at_open)
                end_mark = trade["exit"]["spread_fill"]
            daily += self.move(trade, end_mark, point)
            if should_exit:
                cost += self.close(trade, at_open=at_open)
                exited.append(trade)
        return daily, cost, fill_wealth, exited

    def skip(
        self,
        candidate: dict[str, Any],
        fill_wealth: float,
        budget: float,
        margin: float,
        *,
        volume_cap: int = 0,
    ) -> None:
        if self.metrics_only:
            return
        if volume_cap == 0:
            why = "Лимит объёма входа: объём свечи недостаточен для одного спреда."
        elif fill_wealth < -SHORTFALL_TOLERANCE:
            why = "Свободный капитал отрицателен; новые входы временно заблокированы до восстановления баланса."
        else:
            why = "Недостаточно средств на один спред, издержки и обязательный резерв."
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

    def enter(
        self,
        candidates: list[dict[str, Any]],
        fill_wealth: float,
    ) -> tuple[float, float, list[dict[str, Any]]]:
        if not candidates or not self.entry_eligible:
            return 0.0, 0.0, []
        cap_percent = float(self.terms.settings.entry_volume_cap_percent)
        volume_cap = volume_cap_quantity(self.row, cap_percent)
        daily = cost = 0.0
        entered: list[dict[str, Any]] = []
        avail = fill_wealth
        for candidate in candidates:
            margin, costs = self.terms.at_fill(
                candidate["entry"], self.index, at_open=self.terms.open_fill
            )
            # Money-availability convention: `fill_wealth` is valued per the fill
            # family (_fill_wealth) — next_open at the last settled LQDT mark,
            # close-family fills with the day's LQDT growth accrued on the settled
            # free cash. append_row() books the day's growth after the bar's fills
            # (the C99 replay keeps the same order). Each entry on the bar sizes
            # against the wealth remaining after the trades already opened on it.
            budget = min(self.initial, avail) if avail > SHORTFALL_TOLERANCE else 0.0
            qty = maximum_quantity(budget, margin, costs)
            qty = min(qty, volume_cap)
            if not qty:
                self.skip(candidate, fill_wealth, budget, margin, volume_cap=volume_cap)
                continue
            candidate.update(
                number=len(self.accepted) + 1,
                quantity=qty,
                margin_rub=round(margin * qty, 2),
                _gross=0.0,
                _funding=0.0,
                _sign=1 if candidate["side"] == "long_spread" else -1,
                _mark=candidate["entry"]["spread_fill"],
            )
            if not self.metrics_only:
                candidate["sizing"] = {
                    "mode": AUTO_SIZING,
                    "available_capital_rub": round(budget, 2),
                    "margin_per_pair_rub": margin,
                    "entry_cost_per_pair_rub": sum(costs.values()),
                    "volume_cap": volume_cap,
                }
                candidate["entry"]["margin_rub"] = candidate["margin_rub"]
            candidate["entry"]["costs"] = {
                key: round(value * qty, 2) for key, value in costs.items()
            }
            entry_cost = sum(candidate["entry"]["costs"].values())
            self.accepted.append(candidate)
            self.events.append(f"ENTRY #{candidate['number']}")
            self.open_trades.append(candidate)
            avail -= margin * qty + entry_cost
            same_day = candidate["exit"]["date"] == self.row["date"]
            end_mark = candidate["exit"]["spread_fill"] if same_day else self.row["spread"]
            daily += (
                self.move(candidate, end_mark, self.terms.point(self.index))
                if (self.eligible or same_day)
                else 0.0
            )
            if same_day:
                cost += self.close(candidate, at_open=False)
                cost += entry_cost
            else:
                cost += entry_cost
            entered.append(candidate)
        return daily, cost, entered

    def append_row(
        self, daily: float, cost: float, funding_set: list[dict[str, Any]]
    ) -> None:
        row, idx = self.row, self.index
        unit_funding = float(row.get("funding_rub") or 0.0)
        contracts = row.get("funding_contracts", 0)
        funding = 0.0
        if contracts:
            for trade in funding_set:
                payment = round(unit_funding * trade["quantity"], 2)
                trade["_gross"] += payment
                trade["_funding"] += payment
                funding += payment
        funding = round(funding, 2)
        daily, cost = round(daily + funding, 2), round(cost, 2)
        self.cumulative = round(self.cumulative + daily - cost, 2)
        # The day's LQDT growth lands here, after the bar's fills. For
        # next_open fills this is the first time the day's mark affects the
        # account; close-family fills already accrued it in the fill valuation
        # (_fill_wealth) — the accrual itself is booked exactly once, here.
        growth = self.prices[idx] / self.prices[idx - 1] if idx else 1.0
        prev_deficit = -self.free if self.free < -SHORTFALL_TOLERANCE else 0.0
        if self.topup_hurdle or prev_deficit:
            self.topup_hurdle = self.topup_hurdle * growth + prev_deficit * (growth - 1.0)
        grown = self.free * growth if self.free > 0 else self.free
        self.wealth = grown + self.posted + daily - cost
        if not self.open_trades:
            self.posted = 0.0
        elif self.eligible or self.entry_eligible:
            self.posted = sum(
                self.terms.posted_margin(idx, trade["quantity"]) for trade in self.open_trades
            )
        self.free = self.wealth - self.posted
        shortfall = self.free < -SHORTFALL_TOLERANCE
        self.shortfalls += int(shortfall)
        excess = self.wealth - self.initial * self.prices[idx] / self.prices[0]
        if self.topup_hurdle:
            excess -= self.topup_hurdle
        self.peak = max(self.peak, excess)
        self.drawdown = max(self.drawdown, self.peak - excess)
        ledger = {
            "date": row["date"],
            "cumulative_net_rub": self.cumulative,
            "account_value_rub": self.wealth,
            "cash_shortfall": shortfall,
        }
        if self.metrics_only:
            ledger["posted_margin_rub"] = self.posted
            ledger["free_cash_rub"] = self.free
        self.ledger.append(ledger)
        if not self.metrics_only:
            funding_q = (
                sum(trade["quantity"] for trade in funding_set) if contracts else 0
            )
            self.full_row(ledger, daily, cost, funding, funding_q)

    def full_row(
        self,
        ledger: dict[str, Any],
        daily: float,
        cost: float,
        funding: float,
        funding_q: int,
    ) -> None:
        row, day = self.row, self.row["date"]
        quantity = sum(trade["quantity"] for trade in self.open_trades)
        net_signed = sum(trade["_sign"] * trade["quantity"] for trade in self.open_trades)
        # `position` is a direction indicator (0/±1), not the signed quantity;
        # the magnitude lives in `quantity`. Consumers (ledger_blocks, carry_*)
        # treat it as a boolean exposure flag.
        if not self.open_trades:
            position = 0
        elif net_signed > 0:
            position = 1
        elif net_signed < 0:
            position = -1
        else:
            position = self.open_trades[0]["_sign"]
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
            mark_pnl_rub=daily,
            costs_rub=cost,
            funding_rub=payment,
            lqdt_on_margin_rub=None,
            event=" + ".join(self.events) or None,
            posted_margin_rub=self.posted,
            free_cash_rub=self.free,
        )

    def run(self, proof: dict[str, Any], marks: dict[str, float]) -> None:
        self.carry = carry_settlement(proof)
        self.prices = [positive(marks[r["date"]], "отметка LQDT") for r in self.terms.rows]
        by_day: dict[str, list[dict[str, Any]]] = {}
        for trade in proof["trades"]:
            by_day.setdefault(trade["entry"]["date"], []).append(trade)
        for index, row in enumerate(self.terms.rows):
            self.index, self.row = index, row
            self.eligible = bool(row.get("volume_eligible", True))
            self.entry_eligible = bool(row.get("entry_eligible", self.eligible))
            self.exit_eligible = bool(row.get("exit_eligible", self.eligible))
            self.events: list[str] = []
            fill_wealth = self._fill_wealth(self.wealth)
            # Trades open during this bar: those open before the bar plus every
            # trade entered on it. Each accrues the bar's funding per its quantity.
            funding_set = list(self.open_trades)
            daily_exit, cost_exit, _, exited = self.exit()
            # The entry budget is valued after the bar's exits, mirroring the C99
            # replay (fill_wealth grows by the day's LQDT move and the exit P&L/cost).
            daily_entry, cost_entry, entered = self.enter(
                by_day.get(self.row["date"], []), fill_wealth + daily_exit - cost_exit
            )
            funding_set.extend(entered)
            self.append_row(daily_exit + daily_entry, cost_exit + cost_entry, funding_set)
        for trade in self.accepted:
            trade["gross_rub"] = round(trade.pop("_gross"), 2)
            funding = round(trade.pop("_funding"), 2)
            hydrate_trade(
                trade,
                marks,
                funding=None if self.metrics_only else funding,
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
                k: v for k, v in parameters.items() if k not in editable
            }
            selection["parameters"] = {k: v for k, v in parameters.items() if k in editable}
        proof["skipped_entries"] = self.rejected
        proof["sizing"].update(
            **margin_metadata(),
            policy=SIZING_POLICY,
            mode=AUTO_SIZING,
            entry_capital_ceiling_rub=initial,
            exit_cost_reserve="entry_priced_one_side",
            additional_funding_rub=0,
        )
        closed = [t for t in trades if not t.get("open_at_end")]
        gross, costs, hurdle = (
            round(sum(t[k] for t in trades), 2)
            for k in ("gross_rub", "costs_rub", "lqdt_on_margin_rub")
        )
        quantities = [t["quantity"] for t in trades]
        # Fixed-size template rounding disclosures do not describe the replayed account.
        for component in ("gross", "costs", "net"):
            proof["summary"].pop(f"displayed_trade_{component}_rounding_delta_rub", None)
        proof["summary"].update(
            trades=len(trades),
            closed_trades=len(closed),
            open_positions=len(trades) - len(closed),
            winners=sum(t["net_rub"] > 0 for t in closed),
            gross_rub=gross,
            costs_rub=costs,
            net_rub=round(gross - costs, 2),
            cost_totals=cost_totals(trades),
            lqdt_on_margin_rub=hurdle,
            excess_over_lqdt_rub=(
                round(gross - costs - hurdle - self.topup_hurdle, 2)
                if self.topup_hurdle
                else round(gross - costs - hurdle, 2)
            ),
            max_excess_drawdown_rub=round(self.drawdown, 2),
            ledger_reconciliation_rub=round(gross - costs - self.cumulative, 2),
            skipped_entries=len(self.rejected),
            min_quantity=min(quantities, default=0),
            max_quantity=max(quantities, default=0),
            cash_shortfall_rows=self.shortfalls,
        )
        if terms.native:
            proof["summary"]["fx_point_value_drift_rub"] = round(
                sum(t["gross_rub"] - t.get("gross_rub_static", t["gross_rub"]) for t in trades),
                2,
            )
        proof["notes"].extend(
            [
                f"Размер каждого входа — максимум целых спредов при положительном свободном капитале (не выше исходного лимита {initial:,.2f} ₽ из общих настроек); открытые позиции удерживаются и закрываются даже при отрицательном свободном капитале, а новые входы возобновляются после восстановления баланса.",
                (
                    "Размер покрывает ГО, комиссию и проскальзывание входа плюс резерв выхода "
                    "по ценам входа."
                ),
                "Это максимум по модели капитала, не гарантия доступного объёма в стакане. Пропуски записаны отдельно; новая попытка — на следующем входном сигнале стратегии.",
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
        eligible = bool(row.get("volume_eligible", True))
        if not bool(row.get("exit_eligible", eligible)):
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
