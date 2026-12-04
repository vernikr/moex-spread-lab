from __future__ import annotations

from bisect import bisect_left
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from moex_spread_lab.core.margin import pair_margin

from ..calendar_eval import row_dict
from ..calendar_ruonia.engine import implied_ruonia_deviation_pp, window_dividend_rub
from .contracts import ASSETS, MIN_H1_CALENDAR_OBSERVATIONS, spread_id
from .h1_candles import (
    asof_before,
    candle_timestamp,
    fetch_h1_candles,
    finite_num,
    read_h1_candles,
    select_h1_source_mode,
)

_H1_ROW_KEYS = (
    "date",
    "timestamp",
    "session_date",
    "benchmark_mark_date",
    "spread",
    "open_spread",
    "spread_price",
    "spread_open_price",
    "near_close",
    "far_close",
    "near_price",
    "far_price",
    "near_open_price",
    "far_open_price",
    "near_open",
    "far_open",
    "near_volume",
    "far_volume",
    "spread_volume",
    "spread_trades",
    "spread_last_trade",
    "min_volume",
    "liquidity_cumulative_before",
    "liquidity_cumulative",
    "prior_bar_volume",
    "volume_eligible",
    "signal_eligible",
    "has_open_quote",
    "dev_pp",
    "ruonia_rate",
    "ruonia_rate_date",
    "fx_rate_date",
    "days_to_near_expiry",
    "dividend_in_window",
    "margin",
    "mult",
    "near_price_raw",
    "far_price_raw",
    "spread_open",
)
_H1_WINDOW_KEYS = "pair spread_instrument near far first_date last_date near_expiry rows observations timeframe price_source price_source_label native_fallback_reason has_native_spread_volume native_spread_order liquidity_source liquidity_gate liquidity_gate_unit liquidity_volume_label liquidity_rule session_count source_hashes"
_SOURCE_KEYS = "near_candles_sha256 far_candles_sha256"


@dataclass
class _H1BuildState:
    is_native: bool
    source_rows: dict[str, dict[str, Any]]
    near_rows: dict[str, dict[str, Any]]
    far_rows: dict[str, dict[str, Any]]
    gate: float
    terms: dict[str, Any]
    config: dict[str, Any]
    expiry_date: date
    dividend: float
    ruonia_dates: list[str]
    rates: dict[str, float]
    benchmark_dates: list[str]
    fx_name: str | None
    fx_dates: list[str]
    fx_values: dict[str, float]
    day_inputs: dict[str, tuple[str | None, float, str, str | None, float | None, int]] = field(
        default_factory=dict
    )
    cum_native: dict[str, float] = field(default_factory=dict)
    cum_near: dict[str, float] = field(default_factory=dict)
    cum_far: dict[str, float] = field(default_factory=dict)
    prev_bar_vol: dict[str, float] = field(default_factory=dict)


def _step_h1_cum_liquidity(
    st: _H1BuildState,
    s_day: str,
    stamp: str,
    nr: dict[str, Any],
    fr: dict[str, Any],
    near_open_raw: float,
    far_open_raw: float,
) -> tuple[float, float, float, Any, float, float, float]:
    if st.is_native:
        a = st.source_rows[stamp]
        g = float(a["close"])
        h = float(a["open"]) if a["open"] is not None else far_open_raw - near_open_raw
        b = max(0.0, float(a.get("volume") or 0.0))
        c = st.cum_native.get(s_day, 0.0)
        d = c + b
        i = st.prev_bar_vol.get(s_day, 0.0)
        st.cum_native[s_day] = d
        st.prev_bar_vol[s_day] = b
        return g, h, b, a.get("volume"), c, d, i
    o, p = float(nr["close"]), float(fr["close"])
    g = p - o
    h = far_open_raw - near_open_raw
    e, f = nr.get("volume"), fr.get("volume")
    b = min(float(e), float(f)) if e is not None and f is not None else 0.0
    j, k = st.cum_near.get(s_day, 0.0), st.cum_far.get(s_day, 0.0)
    c = min(j, k)
    m = float(e) if e is not None else 0.0
    n = float(f) if f is not None else 0.0
    st.cum_near[s_day], st.cum_far[s_day] = j + m, k + n
    d = min(st.cum_near[s_day], st.cum_far[s_day])
    i = st.prev_bar_vol.get(s_day, 0.0)
    st.prev_bar_vol[s_day] = min(m, n)
    return g, h, b, None, c, d, i


def _resolve_day_inputs(
    st: _H1BuildState, day: str, near_close: float, far_close: float
) -> tuple[str | None, float, str, str | None, float | None, int] | None:
    fx_day, fx = asof_before(st.fx_dates, st.fx_values, day) if st.fx_name else (None, 1.0)
    if fx is None:
        return None
    multiplier = float(st.terms["mult"]) * fx
    index = bisect_left(st.benchmark_dates, day) - 1
    if near_close * multiplier <= 0 or far_close * multiplier <= 0 or index < 0:
        return None
    rate_day, rate = asof_before(st.ruonia_dates, st.rates, day)
    days_to_expiry = (st.expiry_date - date.fromisoformat(day)).days
    result = fx_day, multiplier, st.benchmark_dates[index], rate_day, rate, days_to_expiry
    st.day_inputs[day] = result
    return result


def _h1_row_values(st: _H1BuildState, stamp: str, *, full: bool = True) -> tuple[Any, ...] | None:
    """Row values, or None for an ineligible stamp; `full=False` only proves eligibility.

    The eligibility path (day inputs, positive notionals, cumulative liquidity state and
    margin-input validation) is identical in both modes; metadata-only callers skip the
    implied-RUONIA deviation and the 39-column row tuple.
    """
    s_day = stamp[:10]
    nr, fr = st.near_rows[stamp], st.far_rows[stamp]
    b, c = float(nr["close"]), float(fr["close"])
    near_open_val = nr["open"]
    far_open_val = fr["open"]
    near_open_ok = near_open_val is not None and float(near_open_val) > 0
    far_open_ok = far_open_val is not None and float(far_open_val) > 0
    open_ok = (
        near_open_ok
        and far_open_ok
        and (not st.is_native or st.source_rows[stamp]["open"] is not None)
    )
    e = float(near_open_val) if near_open_val is not None and float(near_open_val) > 0 else b
    f = float(far_open_val) if far_open_val is not None and float(far_open_val) > 0 else c
    day_inputs = st.day_inputs.get(s_day)
    if day_inputs is None:
        day_inputs = _resolve_day_inputs(st, s_day, b, c)
        if day_inputs is None:
            return None
    s, a, benchmark_day, w, o, days_to_expiry = day_inputs
    d, g = b * a, c * a
    if d <= 0 or g <= 0:
        return None
    j, k, m, t, u, n, v = _step_h1_cum_liquidity(st, s_day, stamp, nr, fr, e, f)
    if not full:
        pair_margin(d, g)  # keep the fail-closed margin-input validation, discard the value
        return ()
    p, q = j * a, k * a
    r = n >= st.gate and m > 0
    return (
        stamp,
        stamp,
        s_day,
        benchmark_day,
        p,
        q,
        j,
        k,
        d,
        g,
        b,
        c,
        e,
        f,
        e,
        f,
        nr.get("volume"),
        fr.get("volume"),
        t,
        None,
        None,
        m,
        u,
        n,
        v,
        r,
        r,
        open_ok,
        implied_ruonia_deviation_pp(
            p, d, st.dividend, o, convergence_supported=bool(st.config.get("convergence"))
        ),
        o,
        w,
        s,
        days_to_expiry,
        st.dividend > 0,
        pair_margin(d, g),
        a,
        b,
        c,
        q,
    )


def _build_single_h1_row(st: _H1BuildState, stamp: str) -> dict[str, Any] | None:
    values = _h1_row_values(st, stamp)
    return row_dict(_H1_ROW_KEYS, values) if values is not None else None


def _collect_h1_rows(
    st: _H1BuildState, stamps: list[str], metadata_only: bool
) -> tuple[list[dict[str, Any]], list[str]]:
    rows: list[dict[str, Any]] = []
    accepted: list[str] = []
    for stamp in stamps:
        if metadata_only:
            if _h1_row_values(st, stamp, full=False) is None:
                continue
        else:
            row = _build_single_h1_row(st, stamp)
            if row is None:
                continue
            rows.append(row)
        accepted.append(stamp)
    return rows, accepted


def _filtered_h1_rows(source: Any, first_day: str, last_day: str) -> Any:
    return {
        a: b
        for (a, b) in source["rows"].items()
        if first_day <= a[:10] <= last_day and b["close"] > 0
    }


def build_intraday_window(
    asset: str,
    daily_window: dict[str, Any],
    data: dict[str, Any],
    sources: tuple[dict[str, Any] | None, dict[str, Any] | None, dict[str, Any] | None, str | None],
    *,
    metadata_only: bool = False,
) -> dict[str, Any] | None:
    c, d, b, k = sources
    if c is None or d is None:
        return None
    e, f = daily_window["near"], daily_window["far"]
    first_day, last_day = daily_window["first_date"][:10], daily_window["last_date"][:10]
    near_rows = _filtered_h1_rows(c, first_day, last_day)
    far_rows = _filtered_h1_rows(d, first_day, last_day)
    common = sorted(near_rows.keys() & far_rows.keys())
    if len(common) < 2:
        return None
    native_rows: dict[str, Any] = b["rows"] if b else {}
    native_common = [a for a in common if a in native_rows]
    is_native, source_rows, m, gate, n, o, p = select_h1_source_mode(native_common, b, k)
    i = daily_window["near_expiry"]
    expiry_date = date.fromisoformat(i)
    config = ASSETS[asset]
    fx_name = config.get("fx")
    fx_vals: dict[str, float] = data["fx_factors"].get(fx_name, {}) if fx_name else {}
    ruonia_dates, rates = data["ruonia"]
    st = _H1BuildState(
        is_native=is_native,
        source_rows=source_rows,
        near_rows=near_rows,
        far_rows=far_rows,
        gate=gate,
        terms=data["terms"][asset],
        config=config,
        expiry_date=expiry_date,
        dividend=window_dividend_rub(asset, expiry_date),
        ruonia_dates=ruonia_dates,
        rates=rates,
        benchmark_dates=data["benchmark_dates"],
        fx_name=fx_name,
        fx_dates=sorted(fx_vals),
        fx_values=fx_vals,
    )
    s = native_common if is_native else common
    a, accepted = _collect_h1_rows(st, s, metadata_only)
    if len(accepted) < MIN_H1_CALENDAR_OBSERVATIONS:
        return None
    j = row_dict(_SOURCE_KEYS, (c["sha256"], d["sha256"]))
    if b:
        j["native_spread_candles_sha256"] = b["sha256"]
    result = row_dict(
        _H1_WINDOW_KEYS,
        (
            daily_window["pair"],
            spread_id(e, f),
            e,
            f,
            accepted[0],
            accepted[-1],
            i,
            a,
            len(accepted),
            "1h",
            "native_h1_spread" if is_native else "synthetic_leg_proxy",
            "Нативные часовые свечи календарного спреда"
            if is_native
            else "Синтетический прокси far − near по синхронизированным часовым свечам ног",
            m,
            is_native,
            is_native,
            n,
            gate,
            "контр./сессию",
            o,
            p,
            len({stamp[:10] for stamp in accepted}),
            j,
        ),
    )
    if metadata_only:
        del result["rows"]
    return result


__all__ = [
    "asof_before",
    "build_intraday_window",
    "candle_timestamp",
    "fetch_h1_candles",
    "finite_num",
    "read_h1_candles",
]
