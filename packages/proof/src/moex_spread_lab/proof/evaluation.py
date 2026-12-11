"""Continuous account and benchmark evaluation for proof search."""

from __future__ import annotations

import math
from datetime import date, datetime, time
from typing import Any

from moex_spread_lab.accounting.costs import SHORTFALL_TOLERANCE
from moex_spread_lab.accounting.position_sizing import AUTO_SIZING
from moex_spread_lab.core.constants import ALLOCATION_EPSILON, DATE_ISO_LEN
from moex_spread_lab.core.settings import DEFAULT_INITIAL_CAPITAL_RUB, EvaluationSplit
from moex_spread_lab.core.w0 import W0Error

METHOD = "annual-excess.v2"


def require_sized(proof: dict[str, Any]) -> None:
    """Only free-capital proofs are evaluated; fixed-quantity archives are unsupported."""
    if proof.get("selection", {}).get("sizing") != AUTO_SIZING:
        raise W0Error(
            "Расчёт метрик поддерживает только размер по свободному капиталу: "
            "фиксированное количество контрактов удалено."
        )


def _initial_capital(proof: dict[str, Any]) -> float:
    return float(
        proof.get("sizing", {}).get(
            "initial_capital_rub",
            proof.get("initial_capital_rub", DEFAULT_INITIAL_CAPITAL_RUB),
        )
    )


def _entry_margins(
    rows: list[dict[str, Any]], idx: dict[str, int], trades: list[dict[str, Any]]
) -> list[float]:
    opened = [float(row.get("peak_margin_rub", 0.0)) for row in rows]
    for t in trades:
        pos = idx.get(t["entry"]["date"])
        if pos is not None:
            opened[pos] = max(opened[pos], float(t.get("margin_rub") or 0.0))
    return opened


def _row_free_and_posted(row: dict[str, Any]) -> tuple[float, float]:
    return float(row["free_cash_rub"]), float(row["posted_margin_rub"])


_NO_ANNUAL_ESTIMATE = (
    "Нет положительного капитала или календарного интервала для годовой доходности."
)


def _topup_hurdle_series(
    rows: list[dict[str, Any]], marks: dict[str, float], initial: float
) -> list[float]:
    prev_free = initial
    hurdle = 0.0
    series: list[float] = []
    for i, row in enumerate(rows):
        growth = marks[row["date"]] / marks[rows[i - 1]["date"]] if i else 1.0
        prev_def = -prev_free if prev_free < -SHORTFALL_TOLERANCE else 0.0
        if hurdle or prev_def:
            hurdle = hurdle * growth + prev_def * (growth - 1.0)
        series.append(hurdle)
        prev_free, _ = _row_free_and_posted(row)
    return series


def _step_peak_deficit(
    prev_wealth: float,
    wealth: float,
    prev_free: float,
    free: float,
    m_active: float,
) -> float:
    prev_def = -prev_free if prev_free < -SHORTFALL_TOLERANCE else 0.0
    curr_def = -free if free < -SHORTFALL_TOLERANCE else 0.0
    d_peak = max(prev_def, curr_def)
    if m_active > 0.0:
        if free < -SHORTFALL_TOLERANCE or wealth <= SHORTFALL_TOLERANCE:
            d_peak = max(d_peak, m_active - wealth)
        if prev_free < -SHORTFALL_TOLERANCE or prev_wealth <= SHORTFALL_TOLERANCE:
            d_peak = max(d_peak, m_active - prev_wealth)
    return d_peak


def excess_curve(proof: dict[str, Any], marks: dict[str, float]) -> dict[str, float]:
    """Daily proof ledger minus the accrued LQDT hurdle on margin and rescue top-ups.

    Allocate the *published* hurdle exactly at exit, including rounding. Unlike using
    realized trades alone this marks positions crossing a split and intra-trade losses.
    """
    require_sized(proof)
    ledger: list[dict[str, Any]] = proof["ledger"]
    initial: float = proof["sizing"]["initial_capital_rub"]
    start: float = marks[ledger[0]["date"]]
    topups = _topup_hurdle_series(ledger, marks, initial)
    return {
        r["date"]: r["account_value_rub"] - initial * marks[r["date"]] / start - h
        for r, h in zip(ledger, topups, strict=True)
    }


def _underwater_episode_stats(rows: list[dict[str, Any]]) -> tuple[int, int, int]:
    episodes = 0
    max_bars = 0
    max_sessions = 0
    cur_bars = 0
    cur_sessions: set[str] = set()
    for row in rows:
        if row["cash_shortfall"]:
            if cur_bars == 0:
                episodes += 1
            cur_bars += 1
            cur_sessions.add(str(row.get("session_date") or row["date"][:DATE_ISO_LEN]))
            max_bars = max(max_bars, cur_bars)
            max_sessions = max(max_sessions, len(cur_sessions))
        else:
            cur_bars = 0
            cur_sessions.clear()
    return episodes, max_bars, max_sessions


def account_checks(proof: dict[str, Any]) -> dict[str, Any]:
    """Descriptive cash-path and underwater-episode diagnostics for automatic accounts."""
    rows: list[dict[str, Any]] = proof["ledger"]
    idx = {row["date"]: i for i, row in enumerate(rows)}
    trades: list[dict[str, Any]] = proof.get("trades") or []
    opened = _entry_margins(rows, idx, trades)
    failed = [r for r in rows if r["cash_shortfall"]]
    episodes, max_bars, max_sessions = _underwater_episode_stats(rows)
    initial = _initial_capital(proof)
    prev_wealth, prev_free, prev_posted = initial, initial, 0.0
    max_topup = 0.0
    min_free = math.inf
    for i, row in enumerate(rows):
        wealth = float(row["account_value_rub"])
        free, posted = _row_free_and_posted(row)
        min_free = min(min_free, free)
        m_active = max(prev_posted, posted, opened[i])
        d_peak = _step_peak_deficit(prev_wealth, wealth, prev_free, free, m_active)
        if row["cash_shortfall"] or d_peak > 0.0:
            max_topup = max(max_topup, d_peak)
        prev_wealth, prev_free, prev_posted = wealth, free, posted
    clean_topup = round(max_topup, 2)
    return {
        "cash_shortfall_rows": len(failed),
        "first_cash_shortfall_date": failed[0]["date"] if failed else None,
        "minimum_free_cash_rub": round(min_free, 2),
        "underwater_episodes": episodes,
        "max_underwater_bars": max_bars,
        "max_underwater_sessions": max_sessions,
        "max_virtual_topup_rub": 0.0 if clean_topup == 0.0 else clean_topup,
    }


def as_datetime(value: str) -> datetime:
    """Parse an ISO timestamp or bare ISO date (UTC ``Z`` suffix tolerated)."""
    try:
        return datetime.fromisoformat(value.replace("Z", ""))
    except ValueError:
        return datetime.combine(date.fromisoformat(value), time.min)


def _growth(ratio: float, power: float) -> float:
    return 100 * math.expm1(power * math.log(ratio))


def _annual_result(strategy: float, benchmark: float, days: float) -> dict[str, float] | str:
    excess = strategy - benchmark
    if not math.isfinite(excess):
        return "Годовая оценка не является конечным числом."
    return {
        "strategy_annualized_pct": strategy,
        "lqdt_annualized_pct": benchmark,
        "annualized_excess_pp": excess if abs(excess) >= 1e-10 else 0.0,
        "calendar_days": round(days, 4),
    }


def _calendar_days(start: str, end: str) -> float:
    """Fractional calendar days between two ISO timestamps."""
    return (as_datetime(end) - as_datetime(start)).total_seconds() / 86400


def annualize(
    opening: float, closing: float, anchor_price: float, end_price: float, start: str, end: str
) -> dict[str, float] | str:
    """Annualized strategy and LQDT returns, or the reason no finite estimate exists."""
    days = _calendar_days(start, end)
    if days <= 0 or min(opening, closing) <= 0:
        return _NO_ANNUAL_ESTIMATE
    try:
        strategy = _growth(closing / opening, 365 / days)
        benchmark = _growth(end_price / anchor_price, 365 / days)
    except (OverflowError, ValueError):
        strategy = benchmark = math.inf
    return _annual_result(strategy, benchmark, days)


def annualize_twr(
    log_factor: float,
    anchor_price: float,
    end_price: float,
    start: str,
    end: str,
) -> dict[str, float] | str:
    """Annualize a TWR factor ``exp(log_factor)`` against LQDT.

    ``log_factor`` is a single natural-log sum of per-bar factors (#506 Wave 4),
    identical between the Python and C99 scalar engines (same libm `log` on the
    platform, same operation order), so no mantissa quantization is needed.
    """
    days = _calendar_days(start, end)
    # Python and the C99 scalar kernel can differ by one or two binary ULPs in the
    # accumulated log sum (frexp products quantized the same drift away before
    # Wave 4). Quantize below material precision so both public rankings stay
    # byte-identical across engines; the grid costs <=1e-13 pp of annualized value.
    log_factor = round(log_factor, 15)
    if days <= 0 or not math.isfinite(log_factor):
        return _NO_ANNUAL_ESTIMATE
    try:
        strategy = 100 * math.expm1((365 / days) * log_factor)
        benchmark = _growth(end_price / anchor_price, 365 / days)
    except (OverflowError, ValueError):
        strategy = benchmark = math.inf
    return _annual_result(strategy, benchmark, days)


def _account_series(
    proof: dict[str, Any], rows: list[dict[str, Any]], idx: dict[str, int]
) -> tuple[list[float], list[float], list[float], list[float], bool]:
    opened = _entry_margins(rows, idx, proof.get("trades") or [])
    values = [float(r["account_value_rub"]) for r in rows]
    pairs = [_row_free_and_posted(r) for r in rows]
    frees = [p[0] for p in pairs]
    posteds = [p[1] for p in pairs]
    return values, frees, posteds, opened, any(r["cash_shortfall"] for r in rows)


def _step_twr_log(
    prev_w: float,
    curr_w: float,
    prev_f: float,
    m_active: float,
) -> tuple[float, bool]:
    """Per-bar TWR step as a natural-log factor (#506 Wave 4).

    The decay branch folds the old `floor(log2_decay)` exponent shift into the
    sum: ``log g = log(above_factor) - x``, where ``x`` is the LQDT-bounded
    decay fraction. Same branch structure and operation order as the C
    `step_twr_log` — bit-for-bit C↔Python parity.
    """
    prev_def = -prev_f if prev_f < -SHORTFALL_TOLERANCE else 0.0
    b_start = prev_w + prev_def
    if b_start <= SHORTFALL_TOLERANCE:
        if abs(curr_w - prev_w) <= SHORTFALL_TOLERANCE:
            return 0.0, prev_def > 0.0 or prev_w <= SHORTFALL_TOLERANCE
        floor_init = m_active if m_active > SHORTFALL_TOLERANCE else 1.0
        prev_def = floor_init - prev_w
        b_start = floor_init
    v_end_pre = curr_w + prev_def
    deficit_seen = prev_def > 0.0
    if curr_w >= prev_w - SHORTFALL_TOLERANCE:
        return math.log(v_end_pre / b_start), deficit_seen
    floor_m = m_active if m_active > SHORTFALL_TOLERANCE else b_start
    if v_end_pre >= floor_m - SHORTFALL_TOLERANCE and v_end_pre > SHORTFALL_TOLERANCE:
        return math.log(v_end_pre / b_start), deficit_seen
    above_top = min(b_start, floor_m)
    return math.log(above_top / b_start) - ((above_top - v_end_pre) / floor_m), True


def _twr_log_factor(
    values: list[float],
    frees: list[float],
    posteds: list[float],
    opened: list[float],
    anchor_idx: int,
    end_idx: int,
) -> tuple[float, bool]:
    log_sum = 0.0
    any_deficit = frees[anchor_idx] < -SHORTFALL_TOLERANCE
    for i in range(anchor_idx + 1, end_idx + 1):
        m_active = max(posteds[i - 1], posteds[i], opened[i])
        step_log, step_def = _step_twr_log(values[i - 1], values[i], frees[i - 1], m_active)
        if step_def or frees[i] < -SHORTFALL_TOLERANCE:
            any_deficit = True
        log_sum += step_log
    return log_sum, any_deficit


def annualized_returns(
    proof: dict[str, Any], marks: dict[str, float], split: EvaluationSplit
) -> dict[str, Any]:
    """Two independently annualized wealth returns on the same dates, in percentage points."""
    require_sized(proof)
    start, train_end = split.training[0], split.training[-1]
    end = split.validation[-1] if split.validation else train_end
    ledger: list[dict[str, Any]] = proof["ledger"]
    rows = [r for r in ledger if r["date"] <= end]
    idx = {r["date"]: i for i, r in enumerate(rows)}
    prices = [marks[r["date"]] for r in rows]
    if not all(math.isfinite(v) and v > 0 for v in prices):
        raise W0Error("Непригодная отметка LQDT в расчётном периоде.")
    values, frees, posteds, opened, shortfalls = _account_series(proof, rows, idx)
    anchor = train_end if split.validation else start
    series = (values, frees, posteds, opened)
    result = _annualize_from(series, idx, prices, anchor, end)
    out: dict[str, Any] = {**result, "cash_shortfall": shortfalls}
    if split.validation:
        # The headline above annualizes the validation span only (from the last training
        # mark). The reported window return is over [L, R] from its first date (issue #602).
        out["window"] = _annualize_from(series, idx, prices, start, end)
    return out


def _annualize_from(
    series: tuple[Any, Any, Any, Any],
    idx: dict[str, int],
    prices: list[float],
    anchor: str,
    end: str,
) -> dict[str, float]:
    """One annualized wealth return from `anchor` to the last row, labelled with its span."""
    values, frees, posteds, opened = series
    a_i, b_i = idx[anchor], len(prices) - 1
    log_factor, any_deficit = _twr_log_factor(values, frees, posteds, opened, a_i, b_i)
    result = (
        annualize_twr(log_factor, prices[a_i], prices[b_i], anchor, end)
        if any_deficit
        else annualize(values[a_i], values[b_i], prices[a_i], prices[b_i], anchor, end)
    )
    if isinstance(result, str):
        raise W0Error(result)
    return dict(result)


def missing_exposure(
    proof: dict[str, Any],
    segments: list[tuple[str, tuple[str, ...]]],
    split: EvaluationSplit,
) -> tuple[list[str], list[str]]:
    trades: list[dict[str, Any]] = proof["trades"]
    missing = [
        label
        for label, days in segments
        if not any(t["entry"]["date"] <= days[-1] and t["exit"]["date"] >= days[0] for t in trades)
    ]
    reasons: list[str] = []
    if missing:
        where = (
            "ни на обучении, ни на проверке"
            if len(missing) == 2
            else f"только {missing[0]}"
            if split.validation
            else missing[0]
        )
        reasons.append(f"Открытого спреда не было {where}.")
    return missing, reasons


def _trade_hurdle_at(
    trade: dict[str, Any], index: dict[str, int], marks: dict[str, float], day_idx: int, day: str
) -> float:
    entry, exit_ = trade["entry"]["date"], trade["exit"]["date"]
    entry_idx, exit_idx = index.get(entry), index.get(exit_)
    if entry_idx is None or exit_idx is None or day_idx <= entry_idx:
        return 0.0
    if day_idx >= exit_idx:
        return float(trade["lqdt_on_margin_rub"])
    entry_mark = marks.get(entry, math.nan)
    if entry_mark <= 0 or not math.isfinite(entry_mark):
        return math.nan
    return float(trade["margin_rub"]) * (marks.get(day, math.nan) / entry_mark - 1.0)


def margin_hurdle_at(
    proof: dict[str, Any], index: dict[str, int], marks: dict[str, float], day: str | None
) -> float:
    """Cumulative LQDT opportunity cost accrued on open trades' posted margin up to ``day``."""
    if day is None or day not in index:
        return 0.0
    day_idx = index[day]
    trades: list[dict[str, Any]] = proof.get("trades") or []
    return sum(_trade_hurdle_at(trade, index, marks, day_idx, day) for trade in trades)


def _grow_cash(free_cash: float, start_mark: float | None, end_mark: float | None) -> float:
    if start_mark is None or end_mark is None or start_mark <= 0 or not math.isfinite(start_mark):
        return math.nan
    return max(free_cash, 0.0) * (end_mark / start_mark) + min(free_cash, 0.0)


def scalar_excess(
    closing: float, opening: float, anchor_mark: float | None, end_mark: float | None
) -> float:
    """Period wealth change minus the LQDT return on the period's opening balance."""
    diff = closing - _grow_cash(opening, anchor_mark, end_mark)
    return 0.0 if abs(diff) < ALLOCATION_EPSILON else diff


def matched_period_excess(
    closing: float,
    opening: float,
    end_topup_hurdle: float,
    open_topup_hurdle: float,
    anchor_mark: float | None,
    end_mark: float | None,
) -> float:
    """Sub-period excess over matched LQDT including rescue top-up opportunity cost."""
    if end_topup_hurdle == 0.0 and open_topup_hurdle == 0.0 and opening >= 0.0:
        return scalar_excess(closing, opening, anchor_mark, end_mark)
    if (
        anchor_mark is None
        or end_mark is None
        or anchor_mark <= 0
        or not math.isfinite(anchor_mark)
    ):
        return math.nan
    diff = (closing - end_topup_hurdle) - (opening - open_topup_hurdle) * (end_mark / anchor_mark)
    return 0.0 if abs(diff) < ALLOCATION_EPSILON else diff


def _auto_train_open_wealth(
    proof: dict[str, Any], ledger: list[dict[str, Any]], s_i: int, marks: dict[str, float]
) -> float:
    if s_i == 0:
        return _initial_capital(proof)
    prev_row = ledger[s_i - 1]
    free_prev, posted_prev = _row_free_and_posted(prev_row)
    grown = _grow_cash(free_prev, marks.get(prev_row["date"]), marks.get(ledger[s_i]["date"]))
    return grown + posted_prev


def period_evaluation(
    proof: dict[str, Any], marks: dict[str, float], split: EvaluationSplit
) -> tuple[float, float, float, float]:
    """Return ``(net_change, hurdle, train_x, result_x)`` for the evaluated split."""
    ledger: list[dict[str, Any]] = proof["ledger"]
    index = {row["date"]: i for i, row in enumerate(ledger)}
    train_start, train_end = split.training[0], split.training[-1]
    s_i, e_i = index[train_start], index[train_end]
    prev_day = ledger[s_i - 1]["date"] if s_i > 0 else None
    net_prev = float(ledger[s_i - 1].get("cumulative_net_rub", 0.0)) if s_i > 0 else 0.0
    net_train = float(ledger[e_i]["cumulative_net_rub"])
    h_prev = margin_hurdle_at(proof, index, marks, prev_day)
    h_train = margin_hurdle_at(proof, index, marks, train_end)
    train_net = net_train - net_prev
    train_hurdle = h_train - h_prev
    require_sized(proof)
    topups = _topup_hurdle_series(ledger, marks, _initial_capital(proof))
    train_x = matched_period_excess(
        float(ledger[e_i]["account_value_rub"]),
        _auto_train_open_wealth(proof, ledger, s_i, marks),
        topups[e_i],
        topups[s_i],
        marks.get(train_start),
        marks.get(train_end),
    )
    if not split.validation:
        return train_net, train_hurdle, train_x, train_x
    val_end = split.validation[-1]
    v_i = index[val_end]
    net_change = float(ledger[v_i]["cumulative_net_rub"]) - net_train
    hurdle = margin_hurdle_at(proof, index, marks, val_end) - h_train
    result_x = matched_period_excess(
        float(ledger[v_i]["account_value_rub"]),
        float(ledger[e_i]["account_value_rub"]),
        topups[v_i],
        topups[e_i],
        marks.get(train_end),
        marks.get(val_end),
    )
    return net_change, hurdle, train_x, result_x
