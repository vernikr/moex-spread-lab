"""The one renderer of a sized pair journal into the `execution-proof.v1` payload.

Both routes end here: built-in price strategies and drop-in plugin strategies differ
only in how their intents are produced, never in how the sized account is published.
"""

from __future__ import annotations

from typing import Any

from moex_spread_lab.core.w0 import W0Error, run_id
from moex_spread_lab.strategies import attach_entry_levels

from .pair_payload import apply_pair_notes, merge_pair_series_row
from .payload_tools import TradeSpec, fill_block, point_value, trade_block


def enrich_sized_payload(
    template: dict[str, Any],
    actual: dict[str, Any],
    series: dict[str, Any],
    pair: dict[str, Any],
    provenance: dict[str, Any],
    benchmark: tuple[list[str], dict[str, float]],
    *,
    builtin: bool,
) -> dict[str, Any]:
    """Render a sized journal into the shared pair payload over a market skeleton.

    Market, chart and screen metadata stay with the skeleton; only the sized trades,
    journal, summary and sizing cross into the payload, and the series keeps its
    chart columns with `signal_z` cleared.
    """
    by_date: dict[str, dict[str, Any]] = {row["date"]: row for row in template["series"]}
    enriched_rows: list[dict[str, Any]] = [
        merge_pair_series_row(by_date[row["date"]], row, builtin=builtin)
        for row in actual["series"]
    ]
    indexed: dict[str, dict[str, Any]] = {row["date"]: row for row in enriched_rows}
    far_mult = point_value(series["contracts"][pair["far"]])
    enriched_trades = [
        _enriched_trade(trade, indexed, far_mult, benchmark) for trade in actual["trades"]
    ]
    if abs(actual["summary"]["ledger_reconciliation_rub"]) > 0.02:
        raise W0Error("Учёт плагина не согласован с журналом сделок.")
    actual["summary"]["fx_point_value_drift_rub"] = None
    template.update(
        selection=actual["selection"],
        series=enriched_rows,
        trades=enriched_trades,
        ledger=actual["ledger"],
        summary=actual["summary"],
        sizing=actual["sizing"],
        skipped_entries=actual["skipped_entries"],
    )
    template["provenance"].update({**provenance, **actual["provenance"]})
    apply_pair_notes(template, enriched_trades)
    attach_entry_levels(template)
    template["run_id"] = run_id(
        {
            "selection": template["selection"],
            "series": template["series"],
            "trades": template["trades"],
            "ledger": template["ledger"],
            "sizing": template["sizing"],
            "provenance": template["provenance"],
        }
    )
    return template


def _enriched_fill(
    raw: dict[str, Any], indexed: dict[str, dict[str, Any]], far_mult: float
) -> dict[str, Any]:
    block = fill_block(
        raw["date"],
        raw["spread_fill"],
        raw["near_price"],
        raw["far_price"],
        indexed,
        raw.get("costs"),
        far_value=raw["far_price"] * far_mult,
    )
    block["margin_rub"] = raw.get("margin_rub")
    for key in (
        "quantity",
        "remaining_quantity",
        "reference_volume",
        "reference_volume_source",
        "volume_cap",
        "kind",
        "executed",
    ):
        if key in raw:
            block[key] = raw[key]
    return block


def _enriched_trade(
    trade: dict[str, Any],
    indexed: dict[str, dict[str, Any]],
    far_mult: float,
    benchmark: tuple[list[str], dict[str, float]],
) -> dict[str, Any]:
    """Trade row with real fill blocks rebuilt against the enriched series."""
    blocks = {event: _enriched_fill(trade[event], indexed, far_mult) for event in ("entry", "exit")}
    full = trade_block(
        TradeSpec(
            number=trade["number"],
            side=trade["side"],
            quantity=trade["quantity"],
            signal=trade["signal"],
            entry=blocks["entry"],
            exit=blocks["exit"],
            exit_reason=trade["exit_reason"],
            margin_pair=trade["margin_rub"],
            gross_rub=trade["gross_rub"],
            costs_rub=trade["costs_rub"],
            net_rub=trade["net_rub"],
            open_at_end=trade["open_at_end"],
            funding_rub=trade.get("funding_rub"),
        ),
        benchmark_dates=benchmark[0],
        benchmark_prices=benchmark[1],
    )
    full.update(
        planned_exit=_enriched_fill(trade.get("planned_exit", trade["exit"]), indexed, far_mult),
        exit_fills=[
            _enriched_fill(fill, indexed, far_mult) for fill in trade.get("exit_fills", [])
        ],
        closed_quantity=trade.get("closed_quantity", trade["quantity"]),
        remaining_quantity=trade.get("remaining_quantity", 0),
        exit_liquidity_delay_bars=trade.get("exit_liquidity_delay_bars", 0),
        lqdt_on_margin_rub=trade["lqdt_on_margin_rub"],
        excess_rub=trade["excess_rub"],
        result=trade["result"],
    )
    for key in ("liquidity_unfilled_quantity", "gross_rub_static"):
        if key in trade:
            full[key] = trade[key]
    if "sizing" in trade:
        full["sizing"] = trade["sizing"]
    return full
