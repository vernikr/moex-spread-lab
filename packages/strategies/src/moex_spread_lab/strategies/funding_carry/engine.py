"""Frozen H2/H3 carry hypothesis simulation, LQDT benchmark alignment, and report assembly."""

from __future__ import annotations

import math
import statistics
from bisect import bisect_left
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Any, cast

from moex_spread_lab.core.constants import (
    CARRY_BENCHMARK_CACHE_CAP,
    DEFAULT_INITIAL_CAPITAL_RUB,
)
from moex_spread_lab.core.derived_cache import HashedJSONCache
from moex_spread_lab.core.w0 import W0Error, load_contracts, read_hashed_json

from ..pair_data import mart_benchmark_rows_for, mart_pair_contracts
from .report import (
    build_carry_report,
    build_cost_profile,
    row_side_costs,
    transaction_cost_profile,
)
from .study import CARRY_SCHEMA, CarryStrategyError, _round

__all__ = ["build_carry_strategy", "run_carry_intent_scan", "transaction_cost_profile"]

_BENCHMARK_CACHE: HashedJSONCache[tuple[str, int, int], tuple[dict[str, dict[str, Any]], str]] = (
    HashedJSONCache(CARRY_BENCHMARK_CACHE_CAP)
)
_TRADE_KEYS = "entry_decision_date entry_execution_date exit_decision_date exit_execution_date status gross_pnl transaction_costs net_pnl"


def _kv(keys: str, values: tuple[Any, ...]) -> dict[str, Any]:
    return dict(zip(keys.split(), values, strict=True))


def _benchmark_rows(path: Path) -> tuple[dict[str, dict[str, Any]], str]:
    mart_res = mart_benchmark_rows_for(path)
    if mart_res is not None:
        return mart_res
    resolved = path.resolve()
    try:
        stat = resolved.stat()
    except OSError as exc:
        raise CarryStrategyError(f"cannot read LQDT benchmark {path}: {exc}") from exc
    key = (str(resolved), stat.st_mtime_ns, stat.st_size)
    if (cached := _BENCHMARK_CACHE.get(key)) is not None:
        return cached
    try:
        raw, digest = read_hashed_json(resolved, error=CarryStrategyError, label="LQDT benchmark")
    except CarryStrategyError:
        raise
    except W0Error as exc:
        raise CarryStrategyError(str(exc)) from exc
    if raw.get("schema_version") != "lqdt-lineage.v1":
        raise CarryStrategyError("unsupported LQDT benchmark schema")
    rows: dict[str, dict[str, Any]] = {}
    for item in raw.get("rows", []):
        row = cast(dict[str, Any], item) if isinstance(item, dict) else {}
        if not isinstance(row.get("date"), str):
            raise CarryStrategyError("malformed LQDT benchmark row")
        try:
            price = float(row["price"])
        except (KeyError, TypeError, ValueError) as exc:
            raise CarryStrategyError(f"invalid LQDT benchmark price on {row.get('date')}") from exc
        if price <= 0:
            raise CarryStrategyError(f"LQDT benchmark price must be positive on {row['date']}")
        rows[row["date"]] = {
            "date": row["date"],
            "price": price,
            "source_kind": row.get("source_kind", "unknown"),
            "source_ticker": row.get("source_ticker", "unknown"),
        }
    if not rows:
        raise CarryStrategyError("empty LQDT benchmark")
    _BENCHMARK_CACHE.put(key, (rows, digest))
    return rows, digest


def _benchmark_lookup(
    path: Path, first_date: str
) -> tuple[Callable[[str], dict[str, Any]], dict[str, Any], str]:
    benchmark, digest = _benchmark_rows(path)
    dates = sorted(benchmark)

    def mark(d: str) -> dict[str, Any]:
        idx = bisect_left(dates, d)
        if idx < len(dates) and dates[idx] == d:
            return {**benchmark[d], "mark_kind": "daily_close_same_date"}
        if idx == 0:
            raise CarryStrategyError(f"benchmark has no mark on or before {d}")
        return {**benchmark[dates[idx - 1]], "mark_kind": "prior_daily_close"}

    return mark, mark(first_date), digest


@dataclass
class _Cfg:
    cost_scenario: str
    capital: float
    warmup: int
    buf_days: int
    assign_days: int
    variant: str
    qty: int
    delay: int
    cash_in_lqdt: bool
    slip_ticks: float
    metrics_only: bool


_CFG_KEYS = frozenset(
    {
        "transaction_cost_scenario",
        "initial_capital",
        "warmup_observations",
        "expiry_buffer_days",
        "assignment_window_trading_days",
        "strategy_variant",
        "quantity",
        "execution_delay_rows",
        "cash_in_lqdt",
        "slippage_ticks",
        "metrics_only",
    }
)


def _cfg_as(val: Any, kind: type) -> Any:
    if kind is float:
        ok = isinstance(val, (int, float)) and not isinstance(val, bool)
        ok = ok and math.isfinite(float(val))
    elif kind is int:
        ok = isinstance(val, int) and not isinstance(val, bool)
    else:
        ok = isinstance(val, kind)
    if not ok:
        raise CarryStrategyError("invalid carry strategy parameters")
    return float(val) if kind is float else val


def _parse_cfg(opts: dict[str, Any]) -> _Cfg:
    if unknown := set(opts) - _CFG_KEYS:
        raise TypeError(f"unexpected keyword argument(s): {sorted(unknown)}")
    cfg = _Cfg(
        _cfg_as(opts.get("transaction_cost_scenario", "base"), str),
        _cfg_as(opts.get("initial_capital", DEFAULT_INITIAL_CAPITAL_RUB), float),
        _cfg_as(opts.get("warmup_observations", 20), int),
        _cfg_as(opts.get("expiry_buffer_days", 5), int),
        _cfg_as(opts.get("assignment_window_trading_days", 10), int),
        _cfg_as(opts.get("strategy_variant", "basis_median"), str),
        _cfg_as(opts.get("quantity", 1), int),
        _cfg_as(opts.get("execution_delay_rows", 1), int),
        _cfg_as(opts.get("cash_in_lqdt", False), bool),
        _cfg_as(opts.get("slippage_ticks", 1.0), float),
        _cfg_as(opts.get("metrics_only", False), bool),
    )
    if (
        cfg.capital <= 0
        or cfg.slip_ticks < 0
        or cfg.warmup < 1
        or cfg.buf_days < 0
        or cfg.assign_days < 1
        or cfg.variant not in {"basis_median", "funding_only"}
        or cfg.qty < 1
        or cfg.delay not in (0, 1)
        or (cfg.delay == 0 and cfg.variant != "funding_only")
    ):
        raise CarryStrategyError("invalid carry strategy parameters")
    return cfg


def _expiry_windows(
    rows: list[dict[str, Any]], far: str, far_exp: Any, buf_days: int, assign_days: int
) -> tuple[str, str | None, str]:
    if not isinstance(far_exp, str):
        raise CarryStrategyError(f"invalid expiry for {far}")
    try:
        exp = date.fromisoformat(far_exp)
    except ValueError as exc:
        raise CarryStrategyError(f"invalid expiry for {far}") from exc
    cutoff = (exp - timedelta(days=buf_days)).isoformat()
    obs = [d for r in rows if (d := date.fromisoformat(r["date"])) < exp]
    if obs and obs[-1] >= exp - timedelta(days=4) and len(obs) >= assign_days:
        return cutoff, obs[-assign_days].isoformat(), "observed_common_eod_calendar"
    return cutoff, None, "not_observable_in_input_window"


@dataclass
class _Sim:
    cfg: _Cfg
    rows: list[dict[str, Any]]
    entry_fees: list[float]
    exit_fees: list[float]
    cutoff: str
    assign_start: str | None
    funding: list[float]
    signal_funding: list[float]
    known_on: list[str]
    exec_ok: list[bool]
    basis: list[float] | None
    pos: bool = False
    entry_idx: int | None = None
    entry_dec: str | None = None
    pending: dict[str, Any] | None = None
    cum_gross: float = 0.0
    cum_cost: float = 0.0
    trade_gross: float = 0.0
    trades: list[dict[str, Any]] = field(default_factory=list)
    daily: list[dict[str, Any]] = field(default_factory=list)
    signals: list[dict[str, Any]] = field(default_factory=list)


def _exec_order(s: _Sim, order: dict[str, Any], idx: int, d: str) -> None:
    if order["action"] == "entry":
        if s.pos:
            raise CarryStrategyError("entry attempted while a position is open")
        s.pos, s.entry_idx, s.entry_dec, s.trade_gross = True, idx, order["decision_date"], 0.0
        s.cum_cost += s.entry_fees[idx]
        return
    if not s.pos or s.entry_idx is None or s.entry_dec is None:
        raise CarryStrategyError("exit attempted without an open position")
    exit_fee = s.exit_fees[idx]
    s.cum_cost += exit_fee
    rt_cost = _round(s.entry_fees[s.entry_idx] + exit_fee)
    s.trades.append(
        {
            "entry_decision_date": s.entry_dec,
            "entry_execution_date": s.rows[s.entry_idx]["date"],
            "exit_decision_date": order["decision_date"],
            "exit_execution_date": d,
            "status": "closed_proxy_round_trip",
            "gross_pnl": _round(s.trade_gross),
            "transaction_costs": rt_cost,
            "net_pnl": _round(s.trade_gross - rt_cost),
        }
    )
    s.pos = False
    s.entry_idx = s.entry_dec = None


def _exit_reason(s: _Sim, idx: int, d: str, tr_f: float | None, tr_b: float) -> str | None:
    if s.assign_start is not None and d >= s.assign_start:
        return "perpetual_execution_window"
    if s.basis is not None and s.basis[idx] >= tr_b:
        return "basis_reached_trailing_median"
    if tr_f is not None and (not math.isfinite(tr_f) or tr_f <= 0):
        return "trailing_funding_non_positive"
    return "expiry_buffer" if d >= s.cutoff else None


def _queue_signal(s: _Sim, action: str, reason: str, idx: int, d: str, avail: bool) -> None:
    delay = s.cfg.delay
    s.signals.append({"date": d, "action": action, "reason": reason, "execution_available": avail})
    if not avail:
        return
    order = {"action": action, "execute_index": idx + delay, "decision_date": d}
    if delay == 0:
        _exec_order(s, order, idx, d)
    else:
        s.pending = order


def _row_exec_ok(row: dict[str, Any]) -> bool:
    """Settlement execution needs quotes; turnover is enforced by accounting."""
    near: Any = row.get("near_settle")
    far: Any = row.get("far_settle")
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in (near, far)):
        return False
    nf, ff = float(near), float(far)
    return math.isfinite(nf) and math.isfinite(ff) and nf > 0 and ff > 0


def _can_enter(s: _Sim, idx: int, d: str, tr_f: float | None, tr_b: float) -> bool:
    if d >= s.cutoff or (s.assign_start is not None and d >= s.assign_start):
        return False
    if tr_f is None or not math.isfinite(tr_f) or tr_f <= 0:
        return False
    return s.basis is None or s.basis[idx] <= tr_b


def _step_signal(
    s: _Sim, idx: int, d: str, tr_f: float | None, tr_b: float, inc: float, fund: float
) -> tuple[float, float]:
    if s.pending is not None:
        return inc, fund
    exec_idx = idx + s.cfg.delay
    if s.pos:
        reason = _exit_reason(s, idx, d, tr_f, tr_b)
        if not reason:
            return inc, fund
        avail = exec_idx < len(s.rows) and s.exec_ok[exec_idx]
        if avail and s.cfg.delay == 0:
            lost = s.cfg.qty * s.funding[idx]
            inc, fund = inc - lost, 0.0
            s.cum_gross -= lost
            s.trade_gross -= lost
        _queue_signal(s, "exit", reason, idx, d, avail)
        return inc, fund
    if not _can_enter(s, idx, d, tr_f, tr_b):
        return inc, fund
    reason = (
        "positive_trailing_funding"
        if s.cfg.variant == "funding_only"
        else "positive_trailing_funding_and_low_basis"
    )
    avail = idx + 1 < len(s.rows) and s.exec_ok[idx] and s.exec_ok[exec_idx]
    _queue_signal(s, "entry", reason, idx, d, avail)
    return inc, fund


def _push_daily(
    s: _Sim,
    row: dict[str, Any],
    idx: int,
    d: str,
    pnls: tuple[float, float],
    bench: tuple[Callable[[str], dict[str, Any]] | None, dict[str, Any] | None],
) -> None:
    inc, fund = pnls
    base = {
        "date": d,
        "position": int(s.pos),
        "gross_pnl_increment": _round(inc),
        "near_settle": row.get("near_settle"),
        "far_settle": row.get("far_settle"),
        "near_volume": row.get("near_volume"),
        "far_volume": row.get("far_volume"),
        "daily_funding_included_rub": _round(fund),
    }
    if s.cfg.metrics_only:
        s.daily.append(base)
        return
    mark_fn, start_b = bench
    assert mark_fn is not None and start_b is not None
    b_row = mark_fn(d)
    s_val = s.cfg.capital + s.cum_gross - s.cum_cost
    b_val = s.cfg.capital * float(b_row["price"]) / float(start_b["price"])
    s.daily.append(
        {
            **base,
            "cumulative_gross_pnl": _round(s.cum_gross),
            "cumulative_transaction_costs": _round(s.cum_cost),
            "strategy_value_proxy": _round(s_val),
            "benchmark_value": _round(b_val),
            "X": _round(s_val - b_val),
            "benchmark_source_kind": b_row["source_kind"],
            "benchmark_source_ticker": b_row["source_ticker"],
            "benchmark_mark_kind": b_row["mark_kind"],
            "valuation_status": "EOD_settlement_proxy_not_executable_fill",
            "daily_basis_pnl_contract": float(
                row.get("daily_basis_pnl_short_near_long_far") or 0.0
            ),
            "daily_funding_contract": s.funding[idx],
        }
    )


def _observed_row_funding(row: dict[str, Any]) -> float:
    if "near_swaprate" in row and "near_lot_size" in row:
        return _round(float(row["near_swaprate"]) * float(row["near_lot_size"]))
    return float(row["daily_funding_received_short_near"])


def _window_stats(s: _Sim, idx: int, d: str) -> tuple[float | None, float]:
    w0 = idx - s.cfg.warmup
    tr_f = (
        statistics.fmean(s.signal_funding[w0:idx])
        if all(s.known_on[j] < d for j in range(w0, idx))
        else None
    )
    return tr_f, (statistics.median(s.basis[w0:idx]) if s.basis else 0.0)


@dataclass(slots=True)
class _OpenCarryIntent:
    entry_idx: int
    entry_decision: str
    gross: float = 0.0


def _close_repeated_carry_intents(
    s: _Sim,
    open_intents: list[_OpenCarryIntent],
    idx: int,
    day: str,
) -> None:
    for opened in open_intents:
        exit_fee = s.exit_fees[idx]
        costs = _round(s.entry_fees[opened.entry_idx] + exit_fee)
        s.cum_cost += exit_fee
        s.trades.append(
            _kv(
                _TRADE_KEYS,
                (
                    opened.entry_decision,
                    s.rows[opened.entry_idx]["date"],
                    day,
                    day,
                    "closed_proxy_round_trip",
                    _round(opened.gross),
                    costs,
                    _round(opened.gross - costs),
                ),
            )
        )


def _append_repeated_carry_daily(
    s: _Sim,
    row: dict[str, Any],
    idx: int,
    open_count: int,
    pnl: tuple[float, float],
    bench: tuple[Callable[[str], dict[str, Any]] | None, dict[str, Any] | None],
) -> None:
    s.pos = open_count > 0
    _push_daily(s, row, idx, str(row["date"]), pnl, bench)
    s.daily[-1]["open_trades"] = open_count


def _accrue_repeated_carry(
    s: _Sim, open_intents: list[_OpenCarryIntent], idx: int, row: dict[str, Any]
) -> tuple[float, float]:
    unit_increment = s.cfg.qty * float(row["daily_gross_carry_pnl"])
    unit_funding = s.cfg.qty * s.funding[idx]
    increment = funding = 0.0
    for opened in open_intents:
        if idx > opened.entry_idx:
            opened.gross += unit_increment
            increment += unit_increment
            funding += unit_funding
    s.cum_gross += increment
    return increment, funding


def _append_repeated_signal(s: _Sim, day: str, action: str, reason: str, available: bool) -> None:
    s.signals.append(
        _kv("date action reason execution_available", (day, action, reason, available))
    )


def _try_close_repeated_carry(
    s: _Sim,
    open_intents: list[_OpenCarryIntent],
    idx: int,
    day: str,
    reason: str,
    pnl: tuple[float, float],
) -> tuple[float, float]:
    available = s.exec_ok[idx]
    _append_repeated_signal(s, day, "exit", reason, available)
    if not available:
        return pnl
    unit_funding = s.cfg.qty * s.funding[idx]
    open_count = len(open_intents)
    lost_funding = unit_funding * open_count
    for opened in open_intents:
        opened.gross -= unit_funding
    increment, _ = pnl
    s.cum_gross -= lost_funding
    _close_repeated_carry_intents(s, open_intents, idx, day)
    open_intents.clear()
    return increment - lost_funding, 0.0


def _try_open_repeated_carry(
    s: _Sim, open_intents: list[_OpenCarryIntent], idx: int, day: str
) -> None:
    available = idx + 1 < len(s.rows) and s.exec_ok[idx]
    _append_repeated_signal(s, day, "entry", "positive_trailing_funding", available)
    if available:
        s.cum_cost += s.entry_fees[idx]
        open_intents.append(_OpenCarryIntent(idx, day))


def _apply_repeated_carry_signal(
    s: _Sim,
    open_intents: list[_OpenCarryIntent],
    idx: int,
    day: str,
    stats: tuple[float | None, float],
    pnl: tuple[float, float],
) -> tuple[float, float]:
    trailing_funding, trailing_basis = stats
    reason = _exit_reason(s, idx, day, trailing_funding, trailing_basis)
    if reason is not None:
        return (
            _try_close_repeated_carry(s, open_intents, idx, day, reason, pnl)
            if open_intents
            else pnl
        )
    if _can_enter(s, idx, day, trailing_funding, trailing_basis):
        _try_open_repeated_carry(s, open_intents, idx, day)
    return pnl


def _append_open_carry_intents(s: _Sim, open_intents: list[_OpenCarryIntent]) -> None:
    for opened in open_intents:
        entry_fee = _round(s.entry_fees[opened.entry_idx])
        s.trades.append(
            _kv(
                _TRADE_KEYS,
                (
                    opened.entry_decision,
                    s.rows[opened.entry_idx]["date"],
                    None,
                    None,
                    "open_at_data_end_no_executable_exit",
                    _round(opened.gross),
                    entry_fee,
                    _round(opened.gross - entry_fee),
                ),
            )
        )


def _run_repeated_carry_intents(
    s: _Sim,
    mark_fn: Callable[[str], dict[str, Any]] | None,
    start_b: dict[str, Any] | None,
) -> None:
    open_intents: list[_OpenCarryIntent] = []
    for idx, row in enumerate(s.rows):
        day = str(row["date"])
        pnl = _accrue_repeated_carry(s, open_intents, idx, row)
        if idx >= s.cfg.warmup:
            pnl = _apply_repeated_carry_signal(
                s, open_intents, idx, day, _window_stats(s, idx, day), pnl
            )
        _append_repeated_carry_daily(s, row, idx, len(open_intents), pnl, (mark_fn, start_b))
    _append_open_carry_intents(s, open_intents)


def _run_sim(
    s: _Sim, mark_fn: Callable[[str], dict[str, Any]] | None, start_b: dict[str, Any] | None
) -> None:
    for idx, row in enumerate(s.rows):
        d, inc, fund = str(row["date"]), 0.0, 0.0
        if s.pos and s.entry_idx is not None and idx > s.entry_idx:
            inc = s.cfg.qty * float(row["daily_gross_carry_pnl"])
            fund = s.cfg.qty * s.funding[idx]
            s.cum_gross += inc
            s.trade_gross += inc
        if s.pending is not None and s.pending["execute_index"] == idx:
            _exec_order(s, s.pending, idx, d)
            s.pending = None
        if idx >= s.cfg.warmup:
            tr_f, tr_b = _window_stats(s, idx, d)
            inc, fund = _step_signal(s, idx, d, tr_f, tr_b, inc, fund)
        _push_daily(s, row, idx, d, (inc, fund), (mark_fn, start_b))
    if s.pos and s.entry_idx is not None and s.entry_dec is not None:
        _append_open_carry_intents(s, [_OpenCarryIntent(s.entry_idx, s.entry_dec, s.trade_gross)])


@dataclass(frozen=True, slots=True)
class _CarrySimulation:
    sim: _Sim
    contract_context: tuple[str, str, str, str, dict[str, Any], str, Path]
    benchmark_hash: str
    benchmark_mark: Callable[[str], dict[str, Any]] | None


def _simulate_carry(
    carry_result: dict[str, Any],
    benchmark_path: Path | None,
    contracts_path: Path,
    options: dict[str, Any],
) -> _CarrySimulation:
    cfg = _parse_cfg(options)
    if carry_result.get("schema_version") != CARRY_SCHEMA:
        raise CarryStrategyError("unsupported carry decomposition schema")
    raw_rows = carry_result.get("rows")
    if not isinstance(raw_rows, list):
        raise CarryStrategyError("carry decomposition does not contain the required warmup")
    rows = cast(list[dict[str, Any]], raw_rows)
    if len(rows) <= cfg.warmup:
        raise CarryStrategyError("carry decomposition does not contain the required warmup")
    near, far = carry_result.get("near"), carry_result.get("far")
    if not isinstance(near, str) or not isinstance(far, str):
        raise CarryStrategyError("carry contract identities are required")
    contracts, contracts_hash = mart_pair_contracts(
        contracts_path, near, far, error=CarryStrategyError
    ) or load_contracts(contracts_path, near, far)
    far_exp = contracts[far].get("expiry")
    cutoff, assign_start, assign_status = _expiry_windows(
        rows, far, far_exp, cfg.buf_days, cfg.assign_days
    )
    row_fees = [
        row_side_costs(cfg.cost_scenario, cfg.slip_ticks, contracts[near], contracts[far], row)
        for row in rows
    ]
    sim = _Sim(
        cfg=cfg,
        rows=rows,
        entry_fees=[entry * cfg.qty for entry, _ in row_fees],
        exit_fees=[exit_ * cfg.qty for _, exit_ in row_fees],
        cutoff=cutoff,
        assign_start=assign_start,
        funding=[float(row["daily_funding_received_short_near"]) for row in rows],
        signal_funding=[_observed_row_funding(row) for row in rows],
        known_on=[str(row.get("funding_known_on", "")) for row in rows],
        exec_ok=[_row_exec_ok(row) for row in rows],
        basis=[float(row["basis_far_minus_near"]) for row in rows]
        if cfg.variant == "basis_median"
        else None,
    )
    if cfg.metrics_only:
        mark_fn, start_b, benchmark_hash = None, None, ""
    else:
        if benchmark_path is None:
            raise CarryStrategyError("carry report assembly requires a benchmark path")
        mark_fn, start_b, benchmark_hash = _benchmark_lookup(benchmark_path, str(rows[0]["date"]))
    if cfg.variant == "funding_only" and cfg.delay == 0:
        _run_repeated_carry_intents(sim, mark_fn, start_b)
    else:
        _run_sim(sim, mark_fn, start_b)
    contract_context = (
        near,
        far,
        str(far_exp),
        assign_status,
        contracts,
        contracts_hash,
        contracts_path,
    )
    return _CarrySimulation(sim, contract_context, benchmark_hash, mark_fn)


def run_carry_intent_scan(
    carry_result: dict[str, Any], contracts_path: Path, **options: Any
) -> dict[str, Any]:
    """Run deterministic carry decisions without loading a benchmark or formatting a report."""
    simulation = _simulate_carry(
        carry_result,
        None,
        contracts_path,
        {**options, "metrics_only": True},
    )
    return {
        "trades": simulation.sim.trades,
        "signals": simulation.sim.signals,
        "daily": simulation.sim.daily,
    }


def build_carry_strategy(
    carry_result: dict[str, Any], benchmark_path: Path, contracts_path: Path, **options: Any
) -> dict[str, Any]:
    """Evaluate a frozen carry hypothesis on settlement proxies."""
    simulation = _simulate_carry(carry_result, benchmark_path, contracts_path, options)
    sim = simulation.sim
    if sim.cfg.metrics_only:
        return {"trades": sim.trades, "signals": sim.signals, "daily": sim.daily}
    mark = simulation.benchmark_mark
    if mark is None:
        raise CarryStrategyError("carry report context is incomplete")
    near, far, _, _, contracts, _, _ = simulation.contract_context
    cost_profile = build_cost_profile(
        sim.cfg.cost_scenario, sim.cfg.slip_ticks, contracts[near], contracts[far], sim.rows[-1]
    )
    return build_carry_report(
        sim,
        simulation.contract_context,
        (benchmark_path, simulation.benchmark_hash, mark, cost_profile),
    )
