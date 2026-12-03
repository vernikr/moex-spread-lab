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
    unique_entry_intents,
)

AUTO_SIZING = "max_affordable"
SIZING_POLICY = "max-affordable.v4"


def automatic(request: dict[str, Any]) -> bool:
    return request.get("sizing") == AUTO_SIZING


class _Replay:
    def __init__(self, terms: Terms, initial: float, *, metrics_only: bool) -> None:
        self.terms = terms
        self.initial = self.free = self.wealth = initial
        self.posted = self.cumulative = self.peak = self.drawdown = self.topup_hurdle = 0.0
        self.shortfalls = 0
        self.metrics_only = metrics_only
        self.position: dict[str, Any] | None = None
        self.accepted: list[dict[str, Any]] = []
        self.rejected: list[dict[str, Any]] = []
        self.ledger: list[dict[str, Any]] = []

    def move(self, trade: dict[str, Any], end_mark: float, point: float) -> float:
        change = round(self.sign * (end_mark - self.mark) * point * trade["quantity"], 2)
        trade["_gross"] += change
        self.mark = end_mark
        return change

    def close(self, trade: dict[str, Any], *, at_open: bool) -> float:
        _, costs = self.terms.at_fill(trade["exit"], self.index, at_open=at_open)
        trade["exit"]["costs"] = (
            {}
            if trade.get("open_at_end") and self.carry
            else {key: round(value * trade["quantity"], 2) for key, value in costs.items()}
        )
        self.events.append(f"EXIT #{trade['number']}")
        self.position = None
        return sum(trade["exit"]["costs"].values())

    def _fill_wealth(self, base: float) -> float:
        """Money available at this bar's fill, per the fill-family convention.

        For next_open fills the day's LQDT mark is not yet published at the
        fill, so the account is valued at the last settled mark. For
        close-family fills the day's LQDT mark is known by the fill: the
        settled free cash accrues the day's LQDT growth before sizing — the
        same accrual append_row() books after the bar's fills for next_open.
        Posted margin stays nominal: it is not invested in LQDT (A-11), and a
        negative free balance never accrues growth.
        """
        if self.terms.open_fill or self.index <= 0 or self.free <= 0:
            return base
        return base + self.free * (self.prices[self.index] / self.prices[self.index - 1] - 1.0)

    def exit(self) -> tuple[float, float, float, dict[str, Any] | None]:
        trade = self.position
        if trade is None:
            return 0.0, 0.0, self._fill_wealth(self.wealth), None
        exiting = self.row["date"] == trade["exit"]["date"]
        if exiting and not self.exit_eligible and not trade.get("open_at_end"):
            raise W0Error("exit bar is not exit-eligible")
        should_exit = exiting and (self.exit_eligible or bool(trade.get("open_at_end")))
        if not should_exit and not (self.eligible and not exiting):
            return 0.0, 0.0, self._fill_wealth(self.wealth), trade
        at_open = should_exit and self.terms.open_fill and not trade.get("open_at_end")
        point = (
            self.terms.fill_point(self.index, at_open=at_open)
            if should_exit
            else self.terms.point(self.index)
        )
        daily = self.move(
            trade, trade["exit"]["spread_fill"] if should_exit else self.row["spread"], point
        )
        if not should_exit:
            return daily, 0.0, self._fill_wealth(self.wealth), trade
        cost = self.close(trade, at_open=at_open)
        owner = trade if self.row.get("funding_contracts", 0) else None
        return daily, cost, self._fill_wealth(self.wealth) + daily - cost, owner

    def skip(
        self, candidate: dict[str, Any], fill_wealth: float, budget: float, margin: float
    ) -> None:
        if self.metrics_only:
            return
        why = (
            "Свободный капитал отрицателен; новые входы временно заблокированы до восстановления баланса."
            if fill_wealth < -SHORTFALL_TOLERANCE
            else "Недостаточно средств на один спред, издержки и обязательный резерв."
        )
        self.rejected.append(
            {
                "date": self.row["date"],
                "quantity": 0,
                "reason": why,
                "available_capital_rub": round(budget, 2),
                "margin_per_pair_rub": round(margin, 2),
                "signal": candidate.get("signal"),
            }
        )
        self.events.append("SKIP: " + why)

    def enter(
        self, candidate: dict[str, Any] | None, fill_wealth: float, owner: dict[str, Any] | None
    ) -> tuple[float, float, dict[str, Any] | None]:
        if candidate is None or not self.entry_eligible:
            return 0.0, 0.0, owner
        if self.position is not None:
            raise W0Error("Перекрывающиеся сигналы не поддерживаются одним счётом окна.")
        margin, costs = self.terms.at_fill(
            candidate["entry"], self.index, at_open=self.terms.open_fill
        )
        # Money-availability convention: `fill_wealth` comes from exit() valued
        # per the fill family (_fill_wealth) — next_open at the last settled
        # LQDT mark, close-family fills with the day's LQDT growth accrued on
        # the settled free cash. append_row() books the day's growth into the
        # account after the bar's fills (the C99 replay keeps the same order).
        budget = min(self.initial, fill_wealth) if fill_wealth > SHORTFALL_TOLERANCE else 0.0
        qty = maximum_quantity(budget, margin, costs)
        if not qty:
            self.skip(candidate, fill_wealth, budget, margin)
            return 0.0, 0.0, owner
        candidate.update(
            number=len(self.accepted) + 1,
            quantity=qty,
            margin_rub=round(margin * qty, 2),
            _gross=0.0,
            _funding=0.0,
        )
        if not self.metrics_only:
            candidate["sizing"] = {
                "mode": AUTO_SIZING,
                "available_capital_rub": round(budget, 2),
                "margin_per_pair_rub": margin,
                "entry_cost_per_pair_rub": sum(costs.values()),
            }
            candidate["entry"]["margin_rub"] = candidate["margin_rub"]
        candidate["entry"]["costs"] = {key: round(value * qty, 2) for key, value in costs.items()}
        cost = sum(candidate["entry"]["costs"].values())
        self.accepted.append(candidate)
        self.events.append(f"ENTRY #{candidate['number']}")
        self.position = candidate
        self.sign = 1 if candidate["side"] == "long_spread" else -1
        self.mark = candidate["entry"]["spread_fill"]
        same_day = candidate["exit"]["date"] == self.row["date"]
        end_mark = candidate["exit"]["spread_fill"] if same_day else self.row["spread"]
        daily = (
            self.move(candidate, end_mark, self.terms.point(self.index))
            if (self.eligible or same_day)
            else 0.0
        )
        if same_day:
            cost += self.close(candidate, at_open=False)
        return daily, cost, candidate

    def append_row(self, daily: float, cost: float, owner: dict[str, Any] | None) -> None:
        row, idx = self.row, self.index
        funding_q = (
            owner["quantity"] if owner is not None and row.get("funding_contracts", 0) else 0
        )
        funding = round(float(row.get("funding_rub") or 0.0) * funding_q, 2)
        if owner is not None:
            owner["_gross"] += funding
            owner["_funding"] += funding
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
        if self.position is None:
            self.posted = 0.0
        elif self.eligible or self.entry_eligible:
            self.posted = self.terms.posted_margin(idx, self.position["quantity"])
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
            self.full_row(ledger, daily, cost, funding, funding_q)

    def full_row(
        self, ledger: dict[str, Any], daily: float, cost: float, funding: float, funding_q: int
    ) -> None:
        row, day = self.row, self.row["date"]
        quantity = self.position["quantity"] if self.position is not None else 0
        payment = funding if row.get("funding_rub") is not None else None
        row.update(quantity=quantity, margin_rub=round(self.posted, 2), funding_rub=payment)
        if "funding_contracts" in row:
            row["funding_contracts"] = funding_q
        ledger.update(
            timestamp=row.get("timestamp", day),
            session_date=row.get("session_date", day[:DATE_ISO_LEN]),
            benchmark_mark_date=row.get("benchmark_mark_date"),
            position=self.sign if self.position else 0,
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
        intents = unique_entry_intents(proof["trades"])
        for index, row in enumerate(self.terms.rows):
            self.index, self.row = index, row
            self.eligible = bool(row.get("volume_eligible", True))
            self.entry_eligible = bool(row.get("entry_eligible", self.eligible))
            self.exit_eligible = bool(row.get("exit_eligible", self.eligible))
            self.events: list[str] = []
            daily_exit, cost_exit, fill_wealth, owner = self.exit()
            daily_entry, cost_entry, owner = self.enter(
                intents.get(self.row["date"]), fill_wealth, owner
            )
            self.append_row(daily_exit + daily_entry, cost_exit + cost_entry, owner)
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
    "automatic",
    "maximum_quantity",
    "size_proof",
]
