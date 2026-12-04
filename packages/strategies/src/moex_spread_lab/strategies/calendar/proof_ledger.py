from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from ..base import elapsed_calendar_days
from ..calendar_ruonia.engine import QUARTER_DAYS

_COMPACT_KEYS = "date session_date benchmark_mark_date near far near_open far_open spread volume_eligible entry_eligible exit_eligible spread_volume near_volume far_volume point_value_rub"
_EVENT_KEYS = "date spread_fill spread_fill_rel near_price far_price spread_volume near_volume far_volume costs"
_FULL_KEYS = "date timestamp session_date benchmark_mark_date timeframe near far near_open far_open spread spread_open spread_rel spread_open_rel spread_last_trade_rel spread_last_trade spread_volume volume_eligible signal_eligible entry_eligible exit_eligible spread_trades near_volume far_volume days_to_near_expiry dev_pp ruonia_rate_pct ruonia_rate_date rate_price_per_pp margin_rub point_value_rub"
_LEG_KEYS = "date spread_fill near_price far_price"
_TRADE_KEYS = "number side signal entry exit reason open_at_end"


def _row(keys: str, values: Sequence[Any]) -> dict[str, Any]:
    return dict(zip(keys.split(), values, strict=True))


def rel_pct(value: Any, base: Any) -> float | None:
    try:
        b = float(value)
        a = float(base)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(b) or not math.isfinite(a) or a == 0.0:
        return None
    return round(b / a * 100, 6)


def elapsed_days(start: str, end: str) -> float:
    return round(elapsed_calendar_days(start, end), 4)


@dataclass
class _LedgerSim:
    quantity: int
    by_entry: dict[str, list[dict[str, Any]]]
    by_num: dict[int, dict[str, Any]]
    marked: dict[int, float]
    disp_marked: dict[int, float] = field(default_factory=dict)
    open_trades: list[dict[str, Any]] = field(default_factory=list)
    cumulative: float = 0.0
    ledger: list[dict[str, Any]] = field(default_factory=list)


def _record_mark(sim: _LedgerSim, num: int, raw_delta: float) -> float:
    sim.marked[num] += raw_delta
    target = round(sim.marked[num], 2)
    step = round(target - sim.disp_marked.get(num, 0.0), 2)
    sim.disp_marked[num] = target
    return step


def _position_sign(sim: _LedgerSim) -> int:
    """Direction indicator (0/±1) for the ledger's `position` column.

    `position` is an exposure flag for consumers (ledger_blocks, carry_*);
    the held magnitude lives in the `quantity` column.
    """
    if not sim.open_trades:
        return 0
    net = sum(p["sign"] for p in sim.open_trades)
    if net > 0:
        return 1
    if net < 0:
        return -1
    return sim.open_trades[0]["sign"]


def _step_open_position(
    sim: _LedgerSim,
    row: dict[str, Any],
    day: str,
    pts: tuple[float, float, bool],
    vol_ok: bool,
    ext_ok: bool,
) -> tuple[float, float]:
    close_pt, open_pt, open_fill = pts
    daily = cost = 0.0
    for pos in list(sim.open_trades):
        num = int(pos["number"])
        trade = sim.by_num[num]
        forced = trade["reason"] == "end_of_window"
        if trade["exit"]["date"] == day and (ext_ok or forced):
            end = float(trade["exit"]["spread_fill"])
            pt = open_pt if (open_fill and not forced) else close_pt
            b = _record_mark(sim, num, pos["sign"] * (end - pos["mark"]) * pt)
            e = sum(trade["exit"]["costs"].values())
            sim.open_trades.remove(pos)
            daily += b
            cost += e
            continue
        if vol_ok:
            c = float(row["spread_price"])
            b = _record_mark(sim, num, pos["sign"] * (c - pos["mark"]) * close_pt)
            pos["mark"] = c
            daily += b
    return daily, cost


def _step_entry_position(
    sim: _LedgerSim, row: dict[str, Any], day: str, point: float, vol_ok: bool, ent_ok: bool
) -> tuple[float, float]:
    candidates = sim.by_entry.get(day) if ent_ok else None
    if not candidates:
        return 0.0, 0.0
    daily = cost = 0.0
    for a in candidates:
        num = int(a["number"])
        c = 1 if a["side"] == "long_spread" else -1
        g = sum(a["entry"]["costs"].values())
        d = float(a["entry"]["spread_fill"])
        if a["exit"]["date"] == day and (
            bool(row.get("exit_eligible", vol_ok)) or a["reason"] == "end_of_window"
        ):
            end = float(a["exit"]["spread_fill"])
            b = _record_mark(sim, num, c * (end - d) * point)
            daily += b
            cost += g + sum(a["exit"]["costs"].values())
            continue
        if vol_ok:
            e = float(row["spread_price"])
            b = _record_mark(sim, num, c * (e - d) * point)
            f = e
        else:
            b, f = 0.0, d
        sim.open_trades.append({"sign": c, "mark": f, "number": num})
        daily += b
        cost += g
    return daily, cost


def simulate_marked_ledger(
    rows: list[dict[str, Any]],
    trades: list[dict[str, Any]],
    quantity: int,
    *,
    compact: bool,
    open_fill: bool = False,
    reference_point: float | None = None,
) -> tuple[list[dict[str, Any]], dict[int, float], float]:
    by_entry: dict[str, list[dict[str, Any]]] = {}
    for trade in trades:
        by_entry.setdefault(trade["entry"]["date"], []).append(trade)
    sim = _LedgerSim(
        quantity=quantity,
        by_entry=by_entry,
        by_num={int(a["number"]): a for a in trades},
        marked={int(a["number"]): 0.0 for a in trades},
    )
    for idx, row in enumerate(rows):
        day = row["date"]
        close_pt = float(row["mult"]) * quantity
        raw_open_mult = (
            float(rows[idx - 1]["mult"])
            if idx > 0
            else float(reference_point if reference_point is not None else row["mult"])
        )
        open_pt = raw_open_mult * quantity
        vol_ok = bool(
            row.get("volume_eligible", row.get("min_volume") is not None and row["min_volume"] > 0)
        )
        ent_ok = bool(row.get("entry_eligible", vol_ok))
        ext_ok = bool(row.get("exit_eligible", vol_ok))
        c, d = _step_open_position(sim, row, day, (close_pt, open_pt, open_fill), vol_ok, ext_ok)
        e, f = _step_entry_position(sim, row, day, close_pt, vol_ok, ent_ok)
        a, b = c + e, d + f
        sim.cumulative += a - b
        sim.ledger.append(
            _row("date cumulative_net_rub", (day, round(sim.cumulative, 2)))
            if compact
            else _row(
                "date position quantity mark_pnl_rub costs_rub cumulative_net_rub",
                (
                    day,
                    _position_sign(sim),
                    sim.quantity * len(sim.open_trades),
                    round(a, 2),
                    round(b, 2),
                    round(sim.cumulative, 2),
                ),
            )
        )
    return sim.ledger, sim.marked, sim.cumulative


def compact_series(
    rows: list[dict[str, Any]], series_cache: dict[Any, Any] | None, series_key: Any
) -> list[dict[str, Any]]:
    if series_cache is not None and series_key in series_cache:
        return series_cache[series_key]
    compact = [
        _row(
            _COMPACT_KEYS,
            (
                r["date"],
                r.get("session_date", r["date"][:10]),
                r.get("benchmark_mark_date"),
                r["near_price"],
                r["far_price"],
                r["near_open_price"],
                r["far_open_price"],
                r["spread_price"],
                r.get("volume_eligible", r["min_volume"] > 0),
                r.get("entry_eligible", r.get("volume_eligible", r["min_volume"] > 0)),
                r.get("exit_eligible", r.get("volume_eligible", r["min_volume"] > 0)),
                r.get("spread_volume", r["min_volume"]),
                r["near_volume"],
                r["far_volume"],
                r["mult"],
            ),
        )
        for r in rows
    ]
    if series_cache is not None:
        series_cache[series_key] = compact
    return compact


def full_event_dict(row: dict[str, Any], fee: dict[str, float], is_open: bool) -> dict[str, Any]:
    a = row["spread_open_price"] if is_open else row["spread_price"]
    b = row["far_open_price"] if is_open else row["far_price"]
    c = row["near_open_price"] if is_open else row["near_price"]
    return _row(
        _EVENT_KEYS,
        (
            row["date"],
            a,
            rel_pct(a, b),
            c,
            b,
            row.get("spread_volume", row["min_volume"]),
            row["near_volume"],
            row["far_volume"],
            fee,
        ),
    )


def full_series_row(r: dict[str, Any], tf: str, quantity: int) -> dict[str, Any]:
    vol_ok = r.get("volume_eligible", r["min_volume"] > 0)
    a = r.get("ruonia_rate")
    return _row(
        _FULL_KEYS,
        (
            r["date"],
            r.get("timestamp", r["date"]),
            r.get("session_date", r["date"][:10]),
            r.get("benchmark_mark_date"),
            tf,
            r["near_price"],
            r["far_price"],
            r["near_open_price"],
            r["far_open_price"],
            r["spread_price"],
            r["spread_open_price"],
            rel_pct(r["spread_price"], r["far_price"]),
            rel_pct(r["spread_open_price"], r["far_open_price"]),
            rel_pct(r["spread_last_trade"], r["far_price"]),
            r["spread_last_trade"],
            r.get("spread_volume", r["min_volume"]),
            vol_ok,
            r.get("signal_eligible", vol_ok),
            r.get("entry_eligible", vol_ok),
            r.get("exit_eligible", vol_ok),
            r["spread_trades"],
            r["near_volume"],
            r["far_volume"],
            r["days_to_near_expiry"],
            r["dev_pp"],
            float(a) * 100 if a is not None else None,
            r.get("ruonia_rate_date"),
            r["near_price"] * QUARTER_DAYS / 365 / 100,
            round(r["margin"] * quantity, 2),
            r["mult"],
        ),
    )


def sizing_intents_trades(account: dict[str, Any], is_open: bool) -> list[dict[str, Any]]:
    def leg_event(row: dict[str, Any], use_open: bool) -> dict[str, Any]:
        s_key = "spread_open_price" if use_open else "spread_price"
        n_key = "near_open_price" if use_open else "near_price"
        f_key = "far_open_price" if use_open else "far_price"
        return _row(_LEG_KEYS, (row["date"], row[s_key], row[n_key], row[f_key]))

    return [
        _row(
            _TRADE_KEYS,
            (
                idx,
                "short_spread" if item["direction"] < 0 else "long_spread",
                item["signal"],
                leg_event(item["entry_row"], is_open),
                leg_event(item["exit_row"], is_open and item["reason"] != "end_of_window"),
                item["reason"],
                item["reason"] == "end_of_window",
            ),
        )
        for (idx, item) in enumerate(account["trade_list"], start=1)
    ]
