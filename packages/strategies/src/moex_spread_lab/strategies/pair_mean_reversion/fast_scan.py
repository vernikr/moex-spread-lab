"""Fastcore intent scan and rolling Z-score helpers for ordinary pair mean reversion."""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from importlib import import_module
from typing import Any, cast

from moex_spread_lab.core.constants import (
    DEFAULT_INITIAL_CAPITAL_RUB,
    DEFAULT_MEAN_REVERSION_ENTRY_Z,
    DEFAULT_MEAN_REVERSION_EXIT_Z,
    DEFAULT_MEAN_REVERSION_WINDOW,
    EXIT_Z_MAX,
    EXIT_Z_MIN,
    EXIT_Z_ZERO,
    EXPANDING_WINDOW_SENTINEL,
    MIN_EXPANDING_Z_HISTORY,
    ROLLING_Z_O1_PRODUCT,
    ROLLING_Z_RECOMPUTE_PERIOD,
    UNIT_SPREADS,
)

from ..parameter_validation import mean_reversion_exit_reached, reject_unknown_options
from .series_builder import AnalyticsError
from .series_builder import round_value as _round
from .statistics import (
    expanding_population_stats,
)
from .statistics import (
    population_rolling_stats as _rolling_stats,
)

_fastcore_loader = import_module("moex_spread_lab.core._fastcore_loader")
load_fastcore = cast(Callable[[], Any], _fastcore_loader.load_fastcore)

_ACTION_NAMES = (
    "hold_flat",
    "hold_position",
    "exit",
    "enter_long_spread",
    "enter_short_spread",
    "forced_exit_end_of_sample",
)


def _pos_num(val: Any) -> bool:
    return (
        not isinstance(val, bool)
        and isinstance(val, (int, float))
        and math.isfinite(float(val))
        and float(val) > 0
    )


def row_quote_ok(row: Mapping[str, Any], use_open: bool) -> bool:
    """Whether both fill quotes exist; volume belongs exclusively to accounting."""
    k1, k2 = ("near_open", "far_open") if use_open else ("near_close", "far_close")
    return _pos_num(row.get(k1)) and _pos_num(row.get(k2))


def _rolling_z_with_gaps(
    spread_ticks: list[float],
    lookback: int,
    decision_delay_bars: int,
    vol_ok: list[bool],
) -> list[float | None]:
    bar_z: list[float | None] = [None] * len(spread_ticks)
    history: list[float] = []
    for idx, val in enumerate(spread_ticks):
        if not vol_ok[idx]:
            continue
        if len(history) >= lookback:
            mean, std = _rolling_stats(history[-lookback:])
            bar_z[idx] = (val - mean) / std if std > 0 else None
        history.append(val)
    return [
        bar_z[idx - decision_delay_bars] if idx >= decision_delay_bars else None
        for idx in range(len(spread_ticks))
    ]


def _expanding_rolling_z(
    spread_ticks: list[float],
    decision_delay_bars: int,
    eligible: list[bool] | None,
) -> list[float | None]:
    """Compute strictly prior expanding z-scores, optionally skipping ineligible bars."""
    fc = load_fastcore()
    if fc is not None:
        return (
            fc.compute_rolling_z(spread_ticks, EXPANDING_WINDOW_SENTINEL, decision_delay_bars)
            if eligible is None
            else fc.compute_rolling_z(
                spread_ticks, EXPANDING_WINDOW_SENTINEL, decision_delay_bars, eligible
            )
        )
    stats = expanding_population_stats(spread_ticks, eligible)
    bar_z: list[float | None] = [None] * len(spread_ticks)
    for index, sample in enumerate(stats):
        if sample is not None and sample[1] > 0:
            bar_z[index] = (spread_ticks[index] - sample[0]) / sample[1]
    return [
        bar_z[index - decision_delay_bars] if index >= decision_delay_bars else None
        for index in range(len(spread_ticks))
    ]


def compute_rolling_z(
    spread_ticks: list[float],
    lookback: int,
    decision_delay_bars: int,
    vol_ok: list[bool] | None = None,
) -> list[float | None]:
    """Compute population z-scores from fixed or strictly prior expanding history."""
    if (
        lookback < EXPANDING_WINDOW_SENTINEL
        or lookback == 1
        or decision_delay_bars < 0
        or (vol_ok is not None and len(vol_ok) != len(spread_ticks))
    ):
        raise ValueError("invalid lookback, eligibility mask, or delay")
    if lookback == EXPANDING_WINDOW_SENTINEL:
        return _expanding_rolling_z(spread_ticks, decision_delay_bars, vol_ok)
    if vol_ok is not None and not all(vol_ok):
        return _rolling_z_with_gaps(spread_ticks, lookback, decision_delay_bars, vol_ok)
    fc = load_fastcore()
    if fc is not None:
        return fc.compute_rolling_z(spread_ticks, lookback, decision_delay_bars)
    n = len(spread_ticks)
    result: list[float | None] = [None] * n
    start = lookback + decision_delay_bars
    if n * lookback >= ROLLING_Z_O1_PRODUCT:
        return _rolling_z_o1(spread_ticks, lookback, decision_delay_bars, result, start)
    for index in range(start, n):
        signal_index = index - decision_delay_bars
        window = spread_ticks[signal_index - lookback : signal_index]
        mean, standard_deviation = _rolling_stats(window)
        deviation = spread_ticks[signal_index] - mean
        result[index] = deviation / standard_deviation if standard_deviation > 0 else None
    return result


def _rolling_z_o1(
    spread_ticks: list[float],
    lookback: int,
    decision_delay_bars: int,
    result: list[float | None],
    start: int,
) -> list[float | None]:
    """O(1) sliding z for large `n * lookback` products (#506 Wave 6).

    Sliding sums shifted by the segment anchor (the window's first element at
    the last full recompute, every `ROLLING_Z_RECOMPUTE_PERIOD` slides), so a
    constant window keeps exactly std==0. Same schedule and op order as the C
    kernel — bit-for-bit C↔Python parity; drift bounded <1e-11 z-units.
    """
    s = 0.0
    acc = 0.0
    x0_seg = 0.0
    seg_w0 = -1
    n = len(spread_ticks)
    for index in range(start, n):
        signal_index = index - decision_delay_bars
        w0 = signal_index - lookback
        if seg_w0 != w0:
            if seg_w0 < 0 or w0 % ROLLING_Z_RECOMPUTE_PERIOD == 0:
                x0_seg = spread_ticks[w0]
                s = 0.0
                acc = 0.0
                for j in range(w0, signal_index):
                    d = spread_ticks[j] - x0_seg
                    s += d
                    acc += d * d
            else:
                xn = spread_ticks[signal_index - 1]
                xo = spread_ticks[w0 - 1]
                dn = xn - x0_seg
                do = xo - x0_seg
                s += dn - do
                acc += dn * dn - do * do
            seg_w0 = w0
        mean = x0_seg + s / lookback
        variance = (acc - s * s / lookback) / lookback
        standard_deviation = math.sqrt(variance)
        deviation = spread_ticks[signal_index] - mean
        result[index] = deviation / standard_deviation if standard_deviation > 0 else None
    return result


@dataclass
class BaselineParams:
    initial_capital: float = DEFAULT_INITIAL_CAPITAL_RUB
    lookback: int = DEFAULT_MEAN_REVERSION_WINDOW
    entry_z: float = DEFAULT_MEAN_REVERSION_ENTRY_Z
    exit_z: float = DEFAULT_MEAN_REVERSION_EXIT_Z
    decision_delay_bars: int = 1
    analysis_role: str = "primary_baseline"
    cost_profile: Mapping[str, Any] | None = None
    fill: str = "close"
    cash_in_lqdt: bool = False
    funding_swaprates: dict[str, float] = field(default_factory=dict)
    sizing_intents: bool = False
    metrics_only: bool = False
    precomputed_z: list[float | None] | None = None
    # First row index allowed to decide. None keeps the warmup rule lookback + delay;
    # a liquid sub-period passes 0 because its precomputed z already encodes warmup.
    decision_start: int | None = None


def _optional_start(val: Any) -> int | None:
    if val is None:
        return None
    if isinstance(val, bool) or not isinstance(val, int) or val < 0:
        raise AnalyticsError("invalid baseline parameters")
    return val


def _strict_float(val: Any) -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise AnalyticsError("invalid baseline parameters")
    num = float(val)
    if not math.isfinite(num):
        raise AnalyticsError("invalid baseline parameters")
    return num


def _strict_int(val: Any) -> int:
    if isinstance(val, bool) or not isinstance(val, int):
        raise AnalyticsError("invalid baseline parameters")
    return val


def _strict_bool(val: Any) -> bool:
    if not isinstance(val, bool):
        raise AnalyticsError("invalid baseline parameters")
    return val


def _strict_str(val: Any) -> str:
    if not isinstance(val, str):
        raise AnalyticsError("invalid baseline parameters")
    return val


def parse_baseline_params(options: dict[str, Any]) -> BaselineParams:
    allowed = set(BaselineParams.__dataclass_fields__)
    reject_unknown_options(options, allowed)
    raw_funding = options.get("funding_swaprates")
    if raw_funding is not None and not isinstance(raw_funding, Mapping):
        raise AnalyticsError("invalid baseline parameters")
    funding_map = dict(cast(Mapping[str, float], raw_funding)) if raw_funding else {}
    params = BaselineParams(
        initial_capital=_strict_float(options.get("initial_capital", DEFAULT_INITIAL_CAPITAL_RUB)),
        lookback=_strict_int(options.get("lookback", DEFAULT_MEAN_REVERSION_WINDOW)),
        entry_z=_strict_float(options.get("entry_z", DEFAULT_MEAN_REVERSION_ENTRY_Z)),
        exit_z=_strict_float(options.get("exit_z", DEFAULT_MEAN_REVERSION_EXIT_Z)),
        decision_delay_bars=_strict_int(options.get("decision_delay_bars", 1)),
        analysis_role=_strict_str(options.get("analysis_role", "primary_baseline")),
        cost_profile=options.get("cost_profile"),
        fill=_strict_str(options.get("fill", "close")),
        cash_in_lqdt=_strict_bool(options.get("cash_in_lqdt", False)),
        funding_swaprates=funding_map,
        sizing_intents=_strict_bool(options.get("sizing_intents", False)),
        metrics_only=_strict_bool(options.get("metrics_only", False)),
        precomputed_z=options.get("precomputed_z"),
        decision_start=_optional_start(options.get("decision_start")),
    )
    if (
        params.initial_capital <= 0
        or params.lookback < EXPANDING_WINDOW_SENTINEL
        or params.lookback == 1
        or params.entry_z <= EXIT_Z_ZERO
        or not EXIT_Z_MIN <= params.exit_z <= EXIT_Z_MAX
        or abs(params.exit_z) >= params.entry_z
        or params.decision_delay_bars < 0
        or (
            params.decision_delay_bars == 0
            and (params.analysis_role != "diagnostic_only" or params.fill != "close")
        )
        or params.analysis_role not in {"primary_baseline", "diagnostic_only"}
        or params.fill not in {"close", "open"}
        or (params.sizing_intents and params.analysis_role != "diagnostic_only")
    ):
        raise AnalyticsError("invalid baseline parameters")
    return params


def _fills(row: dict[str, Any], use_open: bool) -> tuple[Any, Any]:
    return (
        (row["near_open"], row["far_open"]) if use_open else (row["near_close"], row["far_close"])
    )


def _fast_trade_row(
    rows: list[dict[str, Any]],
    params: BaselineParams,
    near_multiplier: float,
    far_multiplier: float,
    trade: tuple[int, int, int, float, bool],
) -> dict[str, Any]:
    """One journal row of the C scan: settlement is always by close, fills follow the mode."""
    e_idx, x_idx, pos_val, sig_z, forced = trade
    entry_row, exit_row = rows[e_idx], rows[x_idx]
    e_near, e_far = _fills(entry_row, params.fill == "open")
    x_near, x_far = _fills(exit_row, params.fill == "open" and not forced)
    return {
        "entry_date": entry_row.get("timestamp", entry_row["date"]),
        "exit_date": exit_row.get("timestamp", exit_row["date"]),
        "direction": "long_near_short_far" if pos_val > 0 else "short_near_long_far",
        "quantity": UNIT_SPREADS,
        "entry_near_fill": e_near,
        "entry_far_fill": e_far,
        "exit_near_fill": x_near,
        "exit_far_fill": x_far,
        "entry_spread_fill": _round(e_near * near_multiplier - e_far * far_multiplier),
        "exit_spread_fill": _round(x_near * near_multiplier - x_far * far_multiplier),
        "entry_signal_z": _round(sig_z),
        "exit_reason": "end_of_sample" if forced else "mean_reversion_exit",
    }


def _fast_daily_row(
    row: dict[str, Any],
    act: int,
    pos_val: int,
    swaprates: Mapping[str, float],
    lot_q: float,
) -> dict[str, Any]:
    day = row["date"]
    swaprate = swaprates.get(day) if pos_val else None
    return {
        "date": day,
        "action": _ACTION_NAMES[act],
        "position": 0 if act == 5 else pos_val,
        "funding_rub": _round(-pos_val * float(swaprate) * lot_q) if swaprate is not None else 0.0,
    }


type _OpenIntent = tuple[int, int, float]
type _TradeTuple = tuple[int, int, int, float, bool]


@dataclass
class _RepeatedIntentState:
    open_intents: list[_OpenIntent] = field(default_factory=list)
    trades: list[_TradeTuple] = field(default_factory=list)
    actions: list[tuple[int, int]] = field(default_factory=list)
    net_position: int = 0


def _close_repeated_pair_intents(state: _RepeatedIntentState, index: int, *, forced: bool) -> None:
    state.trades.extend(
        (entry, index, position, entry_z, forced) for entry, position, entry_z in state.open_intents
    )
    state.open_intents.clear()
    state.net_position = 0


def _apply_repeated_pair_signal(
    state: _RepeatedIntentState,
    index: int,
    signal_z: float,
    row_count: int,
    params: BaselineParams,
) -> int:
    remaining: list[_OpenIntent] = []
    exited = False
    for entry, position, entry_z in state.open_intents:
        if mean_reversion_exit_reached(signal_z, position, params.exit_z):
            state.trades.append((entry, index, position, entry_z, False))
            state.net_position -= position
            exited = True
        else:
            remaining.append((entry, position, entry_z))
    if exited:
        state.open_intents = remaining
        return 2
    if index >= row_count - 1 or abs(signal_z) < params.entry_z:
        return 1 if state.open_intents else 0
    position = 1 if signal_z < 0 else -1
    state.open_intents.append((index, position, signal_z))
    state.net_position += position
    return 3 if position > 0 else 4


def _decision_start(params: BaselineParams) -> int:
    if params.decision_start is not None:
        return params.decision_start
    warmup = (
        MIN_EXPANDING_Z_HISTORY if params.lookback == EXPANDING_WINDOW_SENTINEL else params.lookback
    )
    return warmup + params.decision_delay_bars


def _repeated_intent_tuples(
    rows: list[dict[str, Any]], params: BaselineParams
) -> tuple[list[_TradeTuple], list[tuple[int, int]]]:
    assert params.precomputed_z is not None
    state = _RepeatedIntentState()
    start = _decision_start(params)
    use_open = params.fill == "open"
    for index, (row, signal_z) in enumerate(zip(rows, params.precomputed_z, strict=True)):
        action = 1 if state.open_intents else 0
        if index >= start and signal_z is not None and row_quote_ok(row, use_open):
            action = _apply_repeated_pair_signal(state, index, signal_z, len(rows), params)
        state.actions.append((action, state.net_position))
    if state.open_intents:
        end_position = state.net_position
        _close_repeated_pair_intents(state, len(rows) - 1, forced=True)
        state.actions[-1] = (5, end_position)
    return state.trades, state.actions


def repeated_intents_scan(
    rows: list[dict[str, Any]],
    params: BaselineParams,
    near_multiplier: float,
    far_multiplier: float,
    lot_size: float,
) -> dict[str, Any]:
    trade_tuples, action_pairs = _repeated_intent_tuples(rows, params)
    trades = [
        _fast_trade_row(rows, params, near_multiplier, far_multiplier, trade)
        for trade in trade_tuples
    ]
    daily: list[dict[str, Any]] = []
    if params.funding_swaprates:
        lot_q = lot_size * UNIT_SPREADS
        daily = [
            _fast_daily_row(row, action, position, params.funding_swaprates, lot_q)
            for row, (action, position) in zip(rows, action_pairs, strict=True)
        ]
    return {"trades": trades, "daily": daily}


def try_fast_intents_scan(
    rows: list[dict[str, Any]],
    params: BaselineParams,
    near_multiplier: float,
    far_multiplier: float,
    lot_size: float,
) -> dict[str, Any] | None:
    if not (params.metrics_only and params.sizing_intents and params.precomputed_z is not None):
        return None
    use_open = params.fill == "open"
    if not all(row_quote_ok(r, use_open) for r in rows):
        return None
    fc = load_fastcore()
    if fc is None:
        return None
    start_args = () if params.decision_start is None else (params.decision_start,)
    trade_tuples, action_pairs = fc.mean_reversion_scan(
        params.precomputed_z,
        len(rows),
        params.lookback,
        params.decision_delay_bars,
        params.entry_z,
        params.exit_z,
        bool(params.funding_swaprates),
        *start_args,
    )
    trades = [
        _fast_trade_row(
            rows, params, near_multiplier, far_multiplier, (e_idx, x_idx, pos_val, sig_z, forced)
        )
        for e_idx, x_idx, pos_val, sig_z, forced in cast(
            list[tuple[int, int, int, float, bool]], trade_tuples
        )
    ]
    daily: list[dict[str, Any]] = []
    if params.funding_swaprates and action_pairs is not None:
        lot_q = lot_size * UNIT_SPREADS
        daily = [
            _fast_daily_row(row, act, pos_val, params.funding_swaprates, lot_q)
            for row, (act, pos_val) in zip(
                rows, cast(list[tuple[int, int]], action_pairs), strict=True
            )
        ]
    return {"trades": trades, "daily": daily}
