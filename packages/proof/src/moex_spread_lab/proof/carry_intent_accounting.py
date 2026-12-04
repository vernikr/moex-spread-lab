"""Settlement carry accounting for already validated position decisions.

Only the trusted carry study supplies prices and cash flows. A decision cannot
provide a price, funding rate, fee or P&L. Composed into the carry adapter.
"""

from __future__ import annotations

import math
from bisect import bisect_right
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, cast

from moex_spread_lab.accounting.costs import lqdt_overlay_values
from moex_spread_lab.core.w0 import W0Error

type Row = Mapping[str, Any]
type Trade = Mapping[str, Any]
type Acct = tuple[float, Mapping[str, float], Callable[[str], float], float]
type AccountTerms = tuple[float, float | Mapping[str, float], Mapping[str, float]]
type SideCostSpec = float | Callable[[Row], float]


def _valid_side_cost(side_cost: SideCostSpec) -> bool:
    if callable(side_cost):
        return True
    return type(side_cost) in (int, float) and math.isfinite(side_cost) and side_cost >= 0


def _row_fee(side_cost: SideCostSpec, row: Row, quantity: int) -> float:
    unit = float(side_cost(row)) if callable(side_cost) else float(side_cost)
    fee = unit * quantity
    if not math.isfinite(unit) or unit < 0 or not math.isfinite(fee):
        raise W0Error("Переполнение издержек carry.")
    return fee


def _validate_inputs(
    study: object,
    intents: object,
    quantity: int,
    side_cost: SideCostSpec,
    buffer_days: int,
    window_days: int,
) -> None:
    if not isinstance(study, Mapping):
        raise W0Error("Некорректные параметры учёта carry.")
    raw = cast(Mapping[str, Any], study).get("rows")
    if (
        not isinstance(raw, list)
        or not raw
        or not isinstance(intents, list)
        or type(quantity) is not int
        or quantity < 1
        or not _valid_side_cost(side_cost)
        or type(buffer_days) is not int
        or buffer_days < 0
        or type(window_days) is not int
        or window_days < 1
    ):
        raise W0Error("Некорректные параметры учёта carry.")


def _validate_rows(rows: list[Row]) -> None:
    for row in rows:
        for key in (
            "daily_gross_carry_pnl",
            "daily_funding_received_short_near",
            "near_settle",
            "far_settle",
        ):
            if type(row[key]) not in (int, float) or not math.isfinite(row[key]):
                raise ValueError
        if row["near_settle"] <= 0 or row["far_settle"] <= 0:
            raise ValueError


def _validated_dates(
    study: Mapping[str, Any], far_expiry: str | None
) -> tuple[list[Row], date, list[date]]:
    rows: list[Row] = study["rows"]
    try:
        expiry = date.fromisoformat(cast(str, far_expiry))
        dates = [date.fromisoformat(r["date"]) for r in rows]
        if dates != sorted(set(dates)):
            raise ValueError
        _validate_rows(rows)
    except (TypeError, KeyError, ValueError, OverflowError):
        raise W0Error("Некорректные даты или денежные данные carry.") from None
    return rows, expiry, dates


def _invalid_intent(
    trade: Trade,
    positions: tuple[int, int, int, int, bool, object],
    horizon: tuple[list[date], date, date],
) -> bool:
    e, x, sig, prev, terminal, reason = positions
    dates, exp, cutoff = horizon
    return (
        trade.get("side") != "short_spread"
        or type(terminal) is not bool
        or not isinstance(reason, str)
        or not reason
        or sig > e
        or e >= x
        or e <= prev
        or dates[e] >= cutoff
        or dates[x] >= exp
        or _invalid_exit(dates, e, x, cutoff, terminal)
    )


def _invalid_exit(dates: list[date], entry: int, exit_: int, cutoff: date, terminal: bool) -> bool:
    if terminal:
        return exit_ != len(dates) - 1 or dates[exit_] >= cutoff
    return dates[exit_] > cutoff and any(day >= cutoff for day in dates[entry:exit_])


def _indexed_intents(
    rows: list[Row], dates: list[date], expiry: date, cutoff: date, intents: list[Any]
) -> tuple[dict[int, list[Trade]], dict[int, list[Trade]]]:
    """Index uniquely ordered entries while allowing overlaps and shared exits."""
    by_day = {r["date"]: i for i, r in enumerate(rows)}
    entries: dict[int, list[Trade]] = {}
    exits: dict[int, list[Trade]] = {}
    previous_entry = -1
    for item in intents:
        if not isinstance(item, Mapping):
            raise W0Error("Некорректная carry-сделка.")
        trade = cast(Trade, item)
        try:
            e, x, sig = (by_day[trade[k]] for k in ("entry_date", "exit_date", "signal_date"))
            terminal = trade["open_at_end"]
            reason = trade["reason"]
        except (KeyError, TypeError):
            raise W0Error("Неизвестная дата или поле carry-сделки.") from None
        if _invalid_intent(
            trade, (e, x, sig, previous_entry, terminal, reason), (dates, expiry, cutoff)
        ):
            raise W0Error("Carry-сделка нарушает порядок, экспирацию или окно поставки.")
        entries.setdefault(e, []).append(trade)
        if not terminal:
            exits.setdefault(x, []).append(trade)
        previous_entry = e
    return entries, exits


def _account_config(
    initial_capital: object, margin_per_pair: object, benchmark: object, rows: list[Row]
) -> Acct:
    capital = cast(float, initial_capital)
    margins = cast(
        dict[str, float],
        (
            dict(cast(Mapping[str, float], margin_per_pair))
            if isinstance(margin_per_pair, Mapping)
            else dict.fromkeys((r["date"] for r in rows), margin_per_pair)
        ),
    )
    if (
        type(initial_capital) not in (int, float)
        or not math.isfinite(capital)
        or capital <= 0
        or any(
            type(margins.get(r["date"])) not in (int, float)
            or not math.isfinite(margins[r["date"]])
            or margins[r["date"]] <= 0
            for r in rows
        )
        or not isinstance(benchmark, Mapping)
        or not benchmark
    ):
        raise W0Error("Недостаточно данных для оценки счёта carry.")
    marks = cast(Mapping[str, float], benchmark)
    days = sorted(marks)
    if any(
        type(value) not in (int, float) or not math.isfinite(value) or value <= 0
        for value in marks.values()
    ):
        raise W0Error("Некорректные отметки LQDT.")

    def mark(day: str) -> float:
        index = bisect_right(days, day) - 1
        if index < 0:
            raise W0Error("Нет отметки LQDT на начало carry-окна.")
        return marks[days[index]]

    start = mark(rows[0]["date"])
    return capital, margins, mark, start


def _apply_account(daily: list[dict[str, Any]], quantity: int, account: Acct) -> None:
    capital, margins, mark, start = account
    overlay = lqdt_overlay_values(
        capital,
        [r["cumulative_gross_pnl"] - r["cumulative_transaction_costs"] for r in daily],
        [margins[r["date"]] * quantity * int(r.get("open_trades", r["position"])) for r in daily],
        [mark(r["date"]) for r in daily],
    )
    peak = 0.0
    for row, value in zip(daily, overlay.values, strict=True):
        row["strategy_value_proxy"] = round(value, 8)
        row["benchmark_value"] = round(capital * mark(row["date"]) / start, 8)
        row["X"] = round(value - row["benchmark_value"], 8)
        peak = max(peak, row["X"])
        row["H"] = round(peak, 8)
        row["D"] = round(peak - row["X"], 8)


def _expiry_cutoff(dates: list[date], expiry: date, buffer_days: int, window_days: int) -> date:
    observed = [d for d in dates if d < expiry]
    assignment = (
        observed[-window_days]
        if observed and observed[-1] >= expiry - timedelta(days=4) and len(observed) >= window_days
        else None
    )
    cutoff = expiry - timedelta(days=buffer_days)
    if assignment is not None:
        cutoff = min(cutoff, assignment)
    return cutoff


@dataclass(slots=True)
class _OpenCarry:
    trade: Trade
    entry_fee: float
    gross: float = 0.0


def _trade_row(state: _OpenCarry, *, exit_day: str | None) -> dict[str, Any]:
    terminal = exit_day is None
    if terminal and not state.trade["open_at_end"]:
        raise W0Error("Незакрытая позиция carry не помечена как конечная.")
    costs = round(state.entry_fee, 8)
    status = "open_at_data_end_no_executable_exit"
    if not terminal:
        status = "closed_proxy_round_trip"
    gross = round(state.gross, 8)
    return {
        "entry_decision_date": state.trade["signal_date"],
        "entry_execution_date": state.trade["entry_date"],
        "exit_decision_date": exit_day,
        "exit_execution_date": exit_day,
        "status": status,
        "gross_pnl": gross,
        "transaction_costs": costs,
        "net_pnl": round(gross - costs, 8),
    }


def _find_open(active: list[_OpenCarry], trade: Trade) -> _OpenCarry:
    state = next((item for item in active if item.trade is trade), None)
    if state is None:
        raise W0Error("Carry-выход без соответствующего входа.")
    return state


def _append_signal(signals: list[dict[str, Any]], day: str, action: str, reason: object) -> None:
    signals.append({"date": day, "action": action, "reason": reason, "execution_available": True})


def replay_carry_intents(
    study: Mapping[str, Any],
    intents: list[Any],
    *,
    quantity: int,
    side_cost: SideCostSpec,
    far_expiry: str | None,
    window: tuple[int, int] = (5, 10),
    account: AccountTerms | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Replay short-near carry on EOD settlements, rejecting unsafe horizons.

    An ordinary exit receives the price move but not exit-day funding; an open
    end-of-sample position includes its final clearing and pays no exit fee.
    Expiry and the native assignment window always apply. ``window`` is
    (expiry_buffer_days, assignment_window_trading_days); ``account`` is
    (initial_capital, margin_per_pair, benchmark) and switches on the full ledger.
    """
    expiry_buffer_days, assignment_window_trading_days = window
    _validate_inputs(
        study, intents, quantity, side_cost, expiry_buffer_days, assignment_window_trading_days
    )
    rows, expiry, dates = _validated_dates(study, far_expiry)
    cutoff = _expiry_cutoff(dates, expiry, expiry_buffer_days, assignment_window_trading_days)
    entries, exits = _indexed_intents(rows, dates, expiry, cutoff, intents)
    active: list[_OpenCarry] = []
    daily: list[dict[str, Any]] = []
    trades: list[dict[str, Any]] = []
    signals: list[dict[str, Any]] = []
    if not callable(side_cost):
        _row_fee(side_cost, rows[0], quantity)
    cumulative_gross = cumulative_cost = 0.0
    acct: Acct | None = _account_config(*account, rows) if account is not None else None
    for i, row in enumerate(rows):
        day = cast(str, row["date"])
        unit_increment = quantity * float(row["daily_gross_carry_pnl"])
        unit_funding = quantity * float(row["daily_funding_received_short_near"])
        increment = funding = 0.0
        for state in active:
            state.gross += unit_increment
            increment += unit_increment
            funding += unit_funding

        exit_group = exits.get(i, [])
        if exit_group:
            # A signal-wide exit can close many independently opened intents.
            _append_signal(signals, day, "exit", exit_group[0]["reason"])
        for trade in exit_group:
            state = _find_open(active, trade)
            state.gross -= unit_funding  # executable exit precedes this clearing
            increment -= unit_funding
            funding -= unit_funding
            exit_fee = _row_fee(side_cost, row, quantity)
            state.entry_fee += exit_fee
            cumulative_cost += exit_fee
            trades.append(_trade_row(state, exit_day=day))
            active.remove(state)

        for trade in entries.get(i, []):
            _append_signal(
                signals, cast(str, trade["signal_date"]), "entry", trade.get("entry_reason")
            )
            entry_fee = _row_fee(side_cost, row, quantity)
            cumulative_cost += entry_fee
            active.append(_OpenCarry(trade, entry_fee))

        cumulative_gross += increment
        finite_values = [
            increment,
            funding,
            cumulative_gross,
            cumulative_cost,
            *(state.gross for state in active),
        ]
        if not all(map(math.isfinite, finite_values)):
            raise W0Error("Переполнение денежного результата carry.")
        daily.append(
            {
                "date": day,
                "position": int(bool(active)),
                "open_trades": len(active),
                "gross_pnl_increment": round(increment, 8),
                "near_settle": row["near_settle"],
                "far_settle": row["far_settle"],
                "near_volume": row.get("near_volume"),
                "far_volume": row.get("far_volume"),
                "daily_funding_included_rub": round(funding, 8),
                "cumulative_gross_pnl": round(cumulative_gross, 8),
                "cumulative_transaction_costs": round(cumulative_cost, 8),
            }
        )
    if acct is not None:
        _apply_account(daily, quantity, acct)
    trades.extend(_trade_row(state, exit_day=None) for state in active)
    return {"daily": daily, "trades": trades, "signals": signals}
