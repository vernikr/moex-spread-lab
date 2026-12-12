"""Daily mark/cost journals replayed from prepared rows and trades."""

from __future__ import annotations

from collections.abc import Sequence
from math import fsum
from typing import Any, cast

from moex_spread_lab.core.universe import PAIR_UNIVERSE

from .market_window import PairMarketWindow, sessions_for, window_meta
from .payload_tools import PROOF_SCHEMA, events, positive_pair_volume, rel_pct


def _exit_records(trade: dict[str, Any]) -> list[dict[str, Any]]:
    fills_obj = trade.get("exit_fills")
    if isinstance(fills_obj, list) and fills_obj:
        return cast(list[dict[str, Any]], fills_obj)
    return [
        {
            **trade["exit"],
            "quantity": int(trade.get("quantity", 1)),
            "executed": not bool(trade.get("open_at_end")),
        }
    ]


def _apply_exit_records(
    records: list[tuple[dict[str, Any], dict[str, Any]]], quantities: dict[int, int]
) -> float:
    costs = 0.0
    for trade, fill in records:
        costs += sum(cast(dict[str, float], fill.get("costs") or {}).values())
        number = int(trade["number"])
        if fill.get("executed", True):
            quantities[number] = max(0, quantities.get(number, 0) - int(fill["quantity"]))
        else:
            quantities[number] = 0
    return costs


def funding_ledger(
    daily_rows: list[dict[str, Any]],
    trades: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Daily journal for settlement-priced (funding/carry) strategies."""
    by_entry: dict[str, list[dict[str, Any]]] = {}
    by_exit: dict[str, list[tuple[dict[str, Any], dict[str, Any]]]] = {}
    for trade in trades:
        by_entry.setdefault(trade["entry"]["date"], []).append(trade)
        for fill in _exit_records(trade):
            by_exit.setdefault(fill["date"], []).append((trade, fill))
    labels = events(trades)
    cumulative = 0.0
    quantities: dict[int, int] = {}
    ledger: list[dict[str, Any]] = []
    for row in daily_rows:
        day = row["date"]
        step_mark = float(row["gross_pnl_increment"])
        exits = by_exit.get(day, [])
        earlier_exits = [item for item in exits if item[0]["entry"]["date"] != day]
        same_day_exits = [item for item in exits if item[0]["entry"]["date"] == day]
        step_cost = _apply_exit_records(earlier_exits, quantities)
        for entering in by_entry.get(day, []):
            step_cost += sum(cast(dict[str, float], entering["entry"]["costs"] or {}).values())
            quantities[int(entering["number"])] = int(entering.get("quantity", 1))
        step_cost += _apply_exit_records(same_day_exits, quantities)
        cumulative += step_mark - step_cost
        is_open = bool(row["position"])
        held_quantity = sum(quantities.values()) if is_open else 0
        ledger.append(
            {
                "date": day,
                "position": -1 if is_open else 0,
                "quantity": held_quantity,
                "mark_pnl_rub": round(step_mark, 2),
                "funding_rub": round(row["daily_funding_included_rub"], 2),
                "costs_rub": round(step_cost, 2),
                "lqdt_on_margin_rub": None,
                "cumulative_net_rub": round(cumulative, 2),
                "event": labels.get(day),
            }
        )
    return ledger


def pair_selection(
    pair_id: str, strategy: str, timeframe: str, execution: dict[str, Any], params: dict[str, Any]
) -> dict[str, Any]:
    return {
        "universe": PAIR_UNIVERSE,
        "pair": pair_id,
        "strategy": strategy,
        "timeframe": timeframe,
        "fill": execution["fill"],
        "quantity": None,
        "slippage_ticks": float(execution["slippage_ticks"]),
        "parameters": params,
        "initial_capital_rub": execution["initial_capital_rub"],
    }


_FILL_KEYS = ("date", "spread_fill", "near_price", "far_price")


def chart_rows(window: PairMarketWindow, signal_z: dict[str, float | None]) -> list[dict[str, Any]]:
    """Position-neutral chart rows; accounting columns are merged in from the ledger."""
    spec = window.spec
    near, far = spec.pair["near"], spec.pair["far"]
    sessions = sessions_for(window)
    near_sessions, far_sessions = sessions.get(near, {}), sessions.get(far, {})
    near_lot = float(window.series["contracts"][near].get("lot_size") or 1.0)
    rows: list[dict[str, Any]] = []
    for row in window.series["rows"]:
        day = row["date"]
        session_date = row.get("session_date", day[:10])
        funded = day in window.funding_swaprates
        spread_open = row["near_open"] * window.near_mult - row["far_open"] * window.far_mult
        rows.append(
            {
                "date": day,
                "timestamp": row.get("timestamp", day),
                "session_date": session_date,
                "timeframe": window.series["timeframe"],
                "benchmark_mark_kind": row.get("benchmark_mark_kind"),
                "benchmark_mark_date": row.get("benchmark_mark_date"),
                "near_session_volume": near_sessions.get(row.get("timestamp", day)),
                "far_session_volume": far_sessions.get(row.get("timestamp", day)),
                "near": row["near_close"],
                "far": row["far_close"],
                "near_open": row["near_open"],
                "far_open": row["far_open"],
                "spread": row["spread_value"],
                "spread_open": round(spread_open, 8),
                "spread_last_trade": None,
                "spread_rel": rel_pct(row["spread_value"], row["far_close"] * window.far_mult),
                "spread_open_rel": rel_pct(spread_open, row["far_open"] * window.far_mult),
                "spread_last_trade_rel": None,
                "near_volume": row.get("near_volume"),
                "far_volume": row.get("far_volume"),
                "spread_volume": None,
                "spread_trades": None,
                "volume_eligible": positive_pair_volume(row),
                "days_to_near_expiry": None,
                "funding_rub": 0.0 if day in window.marks else None,
                "funding_swaprate_rub_per_unit": window.funding_swaprates.get(day),
                "funding_lot_size": near_lot if funded else None,
                "funding_contracts": 0,
                "funding_source": "MOEX ISS SWAPRATE; EOD settlement history" if funded else None,
                **(
                    window.marks[day].series_fields(window.funding_window.book.marks)
                    if day in window.marks
                    else {}
                ),
                "signal_z": signal_z.get(day),
                "margin_rub": 0.0,
            }
        )
    return rows


def selection_for(window: PairMarketWindow) -> dict[str, Any]:
    spec = window.spec
    return pair_selection(
        spec.pair["pair_id"],
        "mean_reversion",
        window.series["timeframe"],
        spec.execution,
        spec.params,
    )


def _head(window: PairMarketWindow) -> dict[str, Any]:
    """Selection/instrument/window block shared by the metrics and sizing shapes."""
    pair = window.spec.pair
    return {
        "schema_version": PROOF_SCHEMA,
        "universe": PAIR_UNIVERSE,
        "selection": selection_for(window),
        "initial_capital_rub": window.spec.execution["initial_capital_rub"],
        "instrument": {"near": pair["near"], "far": pair["far"], "family": pair["family"]},
        "window": window_meta(window),
    }


def sizing_unit(
    window: PairMarketWindow, unit: dict[str, Any], provenance: dict[str, Any]
) -> dict[str, Any]:
    """Price-only payload handed to `position_sizing.size_proof` (no cost or capital data)."""
    journal = {row["date"]: row for row in unit["series"]}
    series = [
        {
            "date": row["date"],
            "benchmark_mark_date": row.get("benchmark_mark_date"),
            "near": row["near_close"],
            "far": row["far_close"],
            "spread": row["spread_value"],
            "near_open": row["near_open"],
            "far_open": row["far_open"],
            "spread_open": round(
                row["near_open"] * window.near_mult - row["far_open"] * window.far_mult, 8
            ),
            "volume_eligible": positive_pair_volume(row),
            "near_volume": row.get("near_volume"),
            "far_volume": row.get("far_volume"),
            "spread_volume": None,
            "funding_rub": journal.get(row["date"], {}).get("funding_rub"),
            "funding_contracts": journal.get(row["date"], {}).get("funding_contracts", 0),
        }
        for row in window.series["rows"]
    ]
    return {
        **_head(window),
        "contract": {},
        "series": series,
        "trades": unit_intents(unit),
        "provenance": provenance,
    }


def unit_intents(unit: dict[str, Any]) -> list[dict[str, Any]]:
    """Price-only intent list: the only trade shape `position_sizing` replays."""
    return [
        {
            "side": trade["side"],
            "signal": {
                "kind": trade["signal"]["kind"],
                "value": trade["signal"]["value"],
                "date": trade["signal"]["date"],
            },
            "entry": {key: trade["entry"][key] for key in _FILL_KEYS},
            "exit": {key: trade["exit"][key] for key in _FILL_KEYS},
            "exit_reason": trade["exit_reason"],
            "open_at_end": trade["open_at_end"],
        }
        for trade in unit["trades"]
    ]


def apply_raw_trade_totals(
    summary: dict[str, Any],
    trades: list[dict[str, Any]],
    ledger: list[dict[str, Any]],
    raw_totals: Sequence[float],
) -> None:
    """Update summary only; do not mutate the ledger, trade rows or account curve."""
    gross, costs, net = raw_totals
    for name, value in (("gross", gross), ("costs", costs), ("net", net)):
        key = f"{name}_rub"
        rounded = round(value, 2)
        displayed_sum = round(fsum(float(t[key]) for t in trades), 2)
        delta = round(displayed_sum - rounded, 2)
        summary[key] = rounded
        delta_key = f"displayed_trade_{name}_rounding_delta_rub"
        if delta:
            summary[delta_key] = delta
        else:
            summary.pop(delta_key, None)
    hurdle = fsum(float(t["lqdt_on_margin_rub"]) for t in trades)
    summary["excess_over_lqdt_rub"] = round(net - hurdle, 2)
    cumulative = ledger[-1]["cumulative_net_rub"] if ledger else 0.0
    summary["ledger_reconciliation_rub"] = round(round(net, 2) - cumulative, 2)
