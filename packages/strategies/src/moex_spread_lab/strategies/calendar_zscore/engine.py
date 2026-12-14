from __future__ import annotations

import math
import statistics  # retained for entry-band levels only (see #506 Wave 1)
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from moex_spread_lab.core._fastcore_loader import load_fastcore
from moex_spread_lab.core.constants import (
    DEFAULT_FAR_POINT_VALUE_RUB,
    DEFAULT_MEAN_REVERSION_ENTRY_Z,
    DEFAULT_MEAN_REVERSION_EXIT_Z,
    DEFAULT_MEAN_REVERSION_WINDOW,
    EXIT_Z_MAX,
    EXIT_Z_MIN,
    EXIT_Z_ZERO,
    EXPANDING_WINDOW_SENTINEL,
    MIN_EXPANDING_Z_HISTORY,
)
from moex_spread_lab.core.contracts import EntryBandPoint
from moex_spread_lab.core.derived_cache import record_cache_lookup

from ..calendar_support import (
    CALENDAR_EXIT_REASONS,
    calendar_row_buffers,
    elapsed_calendar_days,
    make_calendar_trade,
)
from ..parameter_validation import mean_reversion_exit_reached, reject_unknown_options

_ZSCORE_EXTRA_OPTS = frozenset(
    {
        "entry_z",
        "exit_z",
        "window",
        "max_hold_days",
        "close_before",
        "skip_dividend_windows",
        "close_at_end",
        "z_cache",
        "z_cache_key",
    }
)


@dataclass(frozen=True, slots=True)
class _ZscoreParams:
    delay: int
    fill: str
    entry_z: float
    exit_z: float
    window: int
    max_hold_days: int
    close_before: int
    skip_dividend: bool
    close_at_end: bool
    z_cache: dict[Any, Any] | None
    z_cache_key: Any


def _parse_obs_dt(raw: Any) -> date | datetime:
    a = str(raw)
    if "T" in a:
        return datetime.fromisoformat(a.replace("Z", ""))
    return date.fromisoformat(a[:10])


def _get_cached_obs_dt(
    rows: list[dict[str, Any]], parsed_dts: list[date | datetime | None], index: int
) -> date | datetime:
    a = parsed_dts[index]
    if a is None:
        a = _parse_obs_dt(rows[index]["date"])
        parsed_dts[index] = a
    return a


def _held_days(
    entry_row: Mapping[str, Any],
    row: Mapping[str, Any],
    entry_dt: date | datetime,
    row_dt: date | datetime,
) -> float:
    if isinstance(entry_dt, datetime) and isinstance(row_dt, datetime):
        return (row_dt - entry_dt).total_seconds() / 86400
    if type(entry_dt) is date and type(row_dt) is date:
        return float((row_dt - entry_dt).days)
    return elapsed_calendar_days(str(entry_row["date"]), str(row["date"]))


def _expanding_sample_stats(
    values: list[float], eligible: list[bool]
) -> list[tuple[float, float] | None]:
    stats: list[tuple[float, float] | None] = [None] * len(values)
    count = 0
    mean = 0.0
    squared_deviation = 0.0
    for index, value in enumerate(values):
        if not eligible[index]:
            count = 0
            mean = 0.0
            squared_deviation = 0.0
            continue
        if count >= MIN_EXPANDING_Z_HISTORY:
            variance = squared_deviation / (count - 1)
            stats[index] = (mean, math.sqrt(variance)) if variance > 0.0 else (mean, 0.0)
        delta = value - mean
        count += 1
        mean += delta / count
        delta_after = value - mean
        squared_deviation += delta * delta_after
    return stats


def _expanding_sample_z(values: list[float], eligible: list[bool]) -> list[float]:
    """Compute calendar z-scores from prior expanding sample history."""
    z = [math.nan] * len(values)
    for index, stats in enumerate(_expanding_sample_stats(values, eligible)):
        if stats is not None and stats[1] > 0.0:
            z[index] = (values[index] - stats[0]) / stats[1]
    return z


def _fixed_sample_z(
    values: list[float], eligible: list[bool], window: int, include_current: bool
) -> list[float]:
    length = len(values)
    z = [math.nan] * length
    prefix = [0] * (length + 1)
    for index, is_eligible in enumerate(eligible):
        prefix[index + 1] = prefix[index] + is_eligible
    current_offset = int(include_current)
    for index in range(window - current_offset, length):
        if not eligible[index]:
            continue
        start = index - window + current_offset
        end = index + current_offset
        if prefix[end] - prefix[start] != window:
            continue
        anchor = values[start]
        shifted_sum = 0.0
        for value in values[start:end]:
            shifted_sum += value - anchor
        mean_delta = shifted_sum / window
        mean = anchor + mean_delta
        squared_delta = 0.0
        for value in values[start:end]:
            deviation = (value - anchor) - mean_delta
            squared_delta += deviation * deviation
        standard_deviation = math.sqrt(squared_delta / (window - 1))
        z[index] = (
            (values[index] - mean) / standard_deviation if standard_deviation > 0 else math.nan
        )
    return z


def _compute_sample_z_py(
    rows: list[dict[str, Any]], window: int, include_current: bool
) -> list[float]:
    if window < EXPANDING_WINDOW_SENTINEL:
        raise ValueError("window must be non-negative")
    values = [float(row["spread"]) for row in rows]
    eligible = [bool(row.get("signal_eligible", True)) for row in rows]
    if window == EXPANDING_WINDOW_SENTINEL:
        return _expanding_sample_z(values, eligible)
    if window < MIN_EXPANDING_Z_HISTORY:
        raise ValueError("window must be 0 or at least 2")
    return _fixed_sample_z(values, eligible, window, include_current)


def _exit_reason_py(
    row: Mapping[str, Any],
    z_val: float,
    held: float,
    cfg: _ZscoreParams,
    position: int,
) -> str | None:
    if mean_reversion_exit_reached(z_val, position, cfg.exit_z):
        return "z_reverted"
    if held >= cfg.max_hold_days:
        return "max_hold"
    if int(row["days_to_near_expiry"]) <= cfg.close_before:
        return "near_expiry_buffer"
    return None


def _can_enter_zscore(
    rows: list[dict[str, Any]], z: list[float], index: int, cfg: _ZscoreParams
) -> int | None:
    a = index - cfg.delay
    if a < 0:
        return None
    z_val = z[a]
    if (
        rows[a].get("signal_eligible", True)
        and rows[index].get("entry_eligible", True)
        and not math.isnan(z_val)
        and int(rows[index]["days_to_near_expiry"]) > cfg.close_before
        and abs(z_val) >= cfg.entry_z
    ):
        return a
    return None


@dataclass(slots=True)
class _OpenZscoreIntent:
    entry: dict[str, Any]
    entry_dt: date | datetime
    signal_index: int
    position: int


@dataclass
class _ZscorePyState:
    rows: list[dict[str, Any]]
    z: list[float]
    cfg: _ZscoreParams
    parsed_dts: list[date | datetime | None]
    open_intents: list[_OpenZscoreIntent] = field(default_factory=list)
    trades: list[dict[str, Any]] = field(default_factory=list)


def _close_zscore_intent(
    st: _ZscorePyState, opened: _OpenZscoreIntent, row: dict[str, Any], reason: str
) -> None:
    st.trades.append(
        make_calendar_trade(
            opened.entry,
            row,
            opened.position,
            st.cfg.fill,
            reason,
            ("z", st.rows[opened.signal_index], st.z[opened.signal_index]),
        )
    )


def _try_exit_zscore_py(st: _ZscorePyState, index: int, row: dict[str, Any]) -> None:
    if not st.open_intents or not row.get("exit_eligible", True):
        return
    exit_signal = st.z[index - st.cfg.delay] if index >= st.cfg.delay else math.nan
    row_dt = _get_cached_obs_dt(st.rows, st.parsed_dts, index)
    remaining: list[_OpenZscoreIntent] = []
    for opened in st.open_intents:
        held = _held_days(opened.entry, row, opened.entry_dt, row_dt)
        reason = _exit_reason_py(row, exit_signal, held, st.cfg, opened.position)
        if reason is None:
            remaining.append(opened)
        else:
            _close_zscore_intent(st, opened, row, reason)
    st.open_intents = remaining


def _try_enter_zscore_py(st: _ZscorePyState, index: int, row: dict[str, Any]) -> None:
    signal_index = _can_enter_zscore(st.rows, st.z, index, st.cfg)
    if signal_index is None:
        return
    st.open_intents.append(
        _OpenZscoreIntent(
            entry=row,
            entry_dt=_get_cached_obs_dt(st.rows, st.parsed_dts, index),
            signal_index=signal_index,
            position=-1 if st.z[signal_index] > 0 else 1,
        )
    )


def _zscore_scan_py(
    rows: list[dict[str, Any]], z: list[float], cfg: _ZscoreParams
) -> list[dict[str, Any]]:
    st = _ZscorePyState(rows=rows, z=z, cfg=cfg, parsed_dts=[None] * len(rows))
    for index, row in enumerate(rows):
        _try_exit_zscore_py(st, index, row)
        _try_enter_zscore_py(st, index, row)
    if cfg.close_at_end:
        for opened in st.open_intents:
            _close_zscore_intent(st, opened, rows[-1], "end_of_window")
    return st.trades


def _cached_sample_z(
    fc: Any,
    rows: list[dict[str, Any]],
    cfg: _ZscoreParams,
    include_current: bool,
    fastcore_args: tuple[Any, ...] = (),
) -> list[float]:
    a = cfg.z_cache
    b = (cfg.z_cache_key, cfg.window, include_current) if a is not None else None
    z: list[float] | None = a.get(b) if a is not None and b is not None else None
    if b is not None:
        record_cache_lookup("zscore", z is not None)
    if z is None:
        z = (
            _compute_sample_z_py(rows, cfg.window, include_current)
            if fc is None
            else fc.calendar_sample_z(*fastcore_args, cfg.window, include_current)
        )
        if a is not None and b is not None:
            a[b] = z
    assert z is not None
    return z


def _zscore_fastcore(
    fc: Any, rows: list[dict[str, Any]], cfg: _ZscoreParams
) -> list[dict[str, Any]]:
    include_current = cfg.delay == 0
    b, _h, c, d, a, e, f, g = calendar_row_buffers(
        rows, z_cache=cfg.z_cache, z_cache_key=cfg.z_cache_key
    )
    z = _cached_sample_z(fc, rows, cfg, include_current, (b, a, g))
    specs: list[tuple[int, int, int, int, int, float]] = fc.calendar_zscore_scan(
        z,
        c,
        d,
        a,
        e,
        f,
        cfg.delay,
        cfg.entry_z,
        cfg.exit_z,
        float(cfg.max_hold_days),
        cfg.close_before,
        cfg.close_at_end,
    )
    return [
        make_calendar_trade(
            rows[a], rows[b], c, cfg.fill, CALENDAR_EXIT_REASONS[d], ("z", rows[e], f)
        )
        for (a, b, c, d, e, f) in specs
    ]


def zscore_trades(
    rows: list[dict[str, Any]], *, delay: int, fill: str, **options: Any
) -> list[dict[str, Any]]:
    reject_unknown_options(options, _ZSCORE_EXTRA_OPTS)
    cfg = _ZscoreParams(
        delay=delay,
        fill=fill,
        entry_z=float(options.get("entry_z", DEFAULT_MEAN_REVERSION_ENTRY_Z)),
        exit_z=float(options.get("exit_z", DEFAULT_MEAN_REVERSION_EXIT_Z)),
        window=int(options.get("window", DEFAULT_MEAN_REVERSION_WINDOW)),
        max_hold_days=int(options.get("max_hold_days", 30)),
        close_before=int(options.get("close_before", 7)),
        skip_dividend=bool(options.get("skip_dividend_windows", True)),
        close_at_end=bool(options.get("close_at_end", False)),
        z_cache=options.get("z_cache"),
        z_cache_key=options.get("z_cache_key"),
    )
    if (
        cfg.delay < 0
        or cfg.window < EXPANDING_WINDOW_SENTINEL
        or 0 < cfg.window < MIN_EXPANDING_Z_HISTORY
        or not math.isfinite(cfg.entry_z)
        or cfg.entry_z <= EXIT_Z_ZERO
        or not math.isfinite(cfg.exit_z)
        or not EXIT_Z_MIN <= cfg.exit_z <= EXIT_Z_MAX
        or abs(cfg.exit_z) >= cfg.entry_z
    ):
        raise ValueError("invalid calendar z-score parameters")
    if not rows or (cfg.skip_dividend and rows[0]["dividend_in_window"]):
        return []
    fc = load_fastcore()
    if fc is not None and cfg.window >= EXPANDING_WINDOW_SENTINEL and cfg.delay >= 0:
        return _zscore_fastcore(fc, rows, cfg)
    z = _cached_sample_z(None, rows, cfg, cfg.delay == 0)
    return _zscore_scan_py(rows, z, cfg)


def _zscore_band_levels(
    sample: list[float],
    window: int,
    entry_z: float,
    point_value: float,
    far_quote: float,
) -> tuple[float | None, float | None, float | None, float | None]:
    if len(sample) != window:
        return None, None, None, None
    mean_rub, std_rub = statistics.mean(sample), statistics.stdev(sample)
    if std_rub <= 0:
        return None, None, None, None
    band = entry_z * std_rub
    buy = (mean_rub - band) / point_value
    sell = (mean_rub + band) / point_value
    if not far_quote:
        return buy, sell, None, None
    return buy, sell, buy / far_quote * 100, sell / far_quote * 100


def _expanding_calendar_band_point(
    date_key: str,
    stats: tuple[float, float] | None,
    entry_z: float,
    point_value: float,
    far_quote: float,
) -> EntryBandPoint:
    if stats is None or stats[1] <= 0.0:
        return EntryBandPoint(date=date_key)
    width = entry_z * stats[1]
    buy = (stats[0] - width) / point_value
    sell = (stats[0] + width) / point_value
    buy_rel = buy / far_quote * 100 if far_quote else None
    sell_rel = sell / far_quote * 100 if far_quote else None
    return EntryBandPoint(
        date=date_key,
        buy_level=buy,
        sell_level=sell,
        buy_level_rel=buy_rel,
        sell_level_rel=sell_rel,
    )


def _expanding_calendar_entry_bands(
    series: list[dict[str, Any]], entry_z: float, same_bar: bool
) -> list[EntryBandPoint]:
    values = [
        float(row["spread"]) * float(row.get("point_value_rub", DEFAULT_FAR_POINT_VALUE_RUB))
        for row in series
    ]
    eligible = [bool(row.get("signal_eligible", True)) for row in series]
    stats = _expanding_sample_stats(values, eligible)
    points: list[EntryBandPoint] = []
    for index, row in enumerate(series):
        date_key = str(row.get("date", ""))
        if not row.get("signal_eligible", True) or (
            same_bar and not row.get("entry_eligible", True)
        ):
            points.append(EntryBandPoint(date=date_key))
            continue
        point_value = float(row.get("point_value_rub", DEFAULT_FAR_POINT_VALUE_RUB))
        points.append(
            _expanding_calendar_band_point(
                date_key, stats[index], entry_z, point_value, float(row["far"])
            )
        )
    return points


def _fixed_calendar_entry_bands(
    series: list[dict[str, Any]], window: int, entry_z: float, same_bar: bool
) -> list[EntryBandPoint]:
    history: list[float] = []
    points: list[EntryBandPoint] = []
    for row in series:
        date_key = str(row.get("date", ""))
        if not row.get("signal_eligible", True):
            history.clear()
            points.append(EntryBandPoint(date=date_key))
            continue
        point_value = float(row.get("point_value_rub", DEFAULT_FAR_POINT_VALUE_RUB))
        current = float(row["spread"]) * point_value
        if same_bar and not row.get("entry_eligible", True):
            history.append(current)
            points.append(EntryBandPoint(date=date_key))
            continue
        sample = [*history, current][-window:] if same_bar else history[-window:]
        buy, sell, buy_rel, sell_rel = _zscore_band_levels(
            sample, window, entry_z, point_value, float(row["far"])
        )
        history.append(current)
        points.append(
            EntryBandPoint(
                date=date_key,
                buy_level=buy,
                sell_level=sell,
                buy_level_rel=buy_rel,
                sell_level_rel=sell_rel,
            )
        )
    return points


def compute_calendar_zscore_entry_bands(
    series: list[dict[str, Any]],
    params: Mapping[str, Any],
    fill: str,
    *,
    far_point_value_rub: float = DEFAULT_FAR_POINT_VALUE_RUB,
) -> list[EntryBandPoint]:
    del far_point_value_rub
    if bool(params.get("skip_dividend_windows", True)) and any(
        bool(row.get("dividend_in_window")) for row in series
    ):
        return [EntryBandPoint(date=str(row.get("date", ""))) for row in series]
    window = int(params["window"])
    if window < EXPANDING_WINDOW_SENTINEL or 0 < window < MIN_EXPANDING_Z_HISTORY:
        raise ValueError("window must be 0 or at least 2")
    entry_z = float(params["entry_z"])
    same_bar = fill == "reference_same_bar"
    if window == EXPANDING_WINDOW_SENTINEL:
        return _expanding_calendar_entry_bands(series, entry_z, same_bar)
    return _fixed_calendar_entry_bands(series, window, entry_z, same_bar)


__all__ = ["compute_calendar_zscore_entry_bands", "zscore_trades"]
