"""Public proof report assembly for causal account sizing."""

from __future__ import annotations

from typing import Any, Protocol

from moex_spread_lab.core.margin import margin_metadata
from moex_spread_lab.core.w0 import run_id

from .costs import cost_totals


class _ReplayTerms(Protocol):
    @property
    def native(self) -> bool: ...

    @property
    def settings(self) -> Any: ...


class ReplayReport(Protocol):
    @property
    def terms(self) -> _ReplayTerms: ...

    accepted: list[dict[str, Any]]
    initial: float
    rejected: list[dict[str, Any]]
    topup_hurdle: float
    drawdown: float
    shortfalls: int
    cumulative: float
    ledger: list[dict[str, Any]]


AUTO_SIZING = "max_affordable"
SIZING_POLICY = "max-affordable-volume-capped.v1"


def report_replay(state: ReplayReport, proof: dict[str, Any], unit_id: str) -> None:
    terms, trades, initial = state.terms, state.accepted, state.initial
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
    proof["skipped_entries"] = state.rejected
    proof["sizing"].update(
        **margin_metadata(),
        policy=SIZING_POLICY,
        mode=AUTO_SIZING,
        entry_capital_ceiling_rub=initial,
        entry_volume_cap_percent=settings.entry_volume_cap_percent,
        exit_volume_cap_percent=settings.entry_volume_cap_percent,
        reference_volume_rule="max(native,min(near,far)); complete-leg-pair-required",
        exit_volume_allocation="shared FIFO by accepted trade number; unfilled remainder carries",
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
        excess_over_lqdt_rub=round(gross - costs - hurdle - state.topup_hurdle, 2),
        max_excess_drawdown_rub=round(state.drawdown, 2),
        ledger_reconciliation_rub=round(gross - costs - state.cumulative, 2),
        skipped_entries=len(state.rejected),
        min_quantity=min(quantities, default=0),
        max_quantity=max(quantities, default=0),
        cash_shortfall_rows=state.shortfalls,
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
            "Каждый вход ограничен долей объёма своей свечи исполнения; пропуски записаны отдельно, а новая попытка требует следующего входного сигнала стратегии.",
            "Выходы делят лимит той же доли объёма свечи по FIFO: исполняется только доступное количество, а остаток продолжает получать P&L, ГО и фондирование до следующих исполнимых баров.",
        ]
    )
    proof["run_id"] = run_id(
        {
            "unit_intents": unit_id,
            "sizing": proof["sizing"],
            "settings": settings.metadata(),
            "trades": trades,
            "ledger": state.ledger,
            "skipped_entries": state.rejected,
        }
    )


__all__ = ["AUTO_SIZING", "SIZING_POLICY", "ReplayReport", "report_replay"]
