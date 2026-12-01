from __future__ import annotations

import hashlib
import json
import math
import os
import urllib.request
from bisect import bisect_left
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path
from typing import Any

from moex_spread_lab.core.constants import (
    ISS_CANDLE_PAGE_SIZE as _ISS_CANDLE_PAGE_SIZE,
)
from moex_spread_lab.core.constants import (
    ISS_MAX_PAGES as _ISS_MAX_PAGES,
)
from moex_spread_lab.data import DataLakeError, MarketDataStore
from moex_spread_lab.data.lake import BarSeries

from ..calendar_eval import row_dict
from ..mart_sources import active_mart
from .contracts import (
    MIN_H1_CALENDAR_OBSERVATIONS,
    MIN_H1_NATIVE_SESSION_VOLUME,
    MIN_H1_PROXY_LEG_SESSION_VOLUME,
)

_CANDLE_KEYS = "begin open close volume"
_SOURCE_KEYS = "secid path sha256 rows"
_DOWNLOAD_KEYS = "schema_version secid interval rows"


def candle_timestamp(value: Any) -> str | None:
    if not isinstance(value, str) or len(value) < 16:
        return None
    a = value[:19].replace(" ", "T")
    try:
        datetime.fromisoformat(a)
    except ValueError:
        return None
    return a


def finite_num(value: Any) -> float | None:
    if type(value) not in (int, float):
        return None
    a = float(value)
    return a if math.isfinite(a) else None


def asof_before(
    days: list[str], values: dict[str, float], day: str
) -> tuple[str | None, float | None]:
    a = bisect_left(days, day) - 1
    if a < 0:
        return None, None
    b = days[a]
    return b, values.get(b)


def _parse_candle_values(
    values: Iterable[tuple[Any, Any, Any, Any]], *, non_negative_vol: bool = True
) -> dict[str, dict[str, Any]]:
    rows: dict[str, dict[str, Any]] = {}
    for begin, open_, close, volume in values:
        if not isinstance(begin, str) or len(begin) < 16:
            continue
        c = begin[:19].replace(" ", "T")
        try:
            datetime.fromisoformat(c)
        except ValueError:
            continue
        d = finite_num(close)
        if d is None:
            continue
        b = finite_num(volume)
        rows[c] = {
            "begin": c,
            "open": finite_num(open_),
            "close": d,
            "volume": ((b if b is not None and b >= 0 else None) if non_negative_vol else b),
        }
    return rows


def _parse_candle_rows(
    raw_rows: list[dict[str, Any]], *, non_negative_vol: bool = True
) -> dict[str, dict[str, Any]]:
    return _parse_candle_values(
        ((a.get("begin"), a.get("open"), a.get("close"), a.get("volume")) for a in raw_rows),
        non_negative_vol=non_negative_vol,
    )


def _h1_source(
    secid: str, path: str, digest: str, rows: dict[str, dict[str, Any]]
) -> tuple[dict[str, Any] | None, str | None]:
    return row_dict(_SOURCE_KEYS, (secid, path, digest, rows)), None


def _read_local_h1_fallback(
    target: Path,
    secid: str,
    cache: dict[str, tuple[tuple[Any, ...], tuple[dict[str, Any] | None, str | None]]],
) -> tuple[dict[str, Any] | None, str | None] | None:
    if not target.exists():
        return None
    try:
        b = target.stat()
        c = "local_1h", str(target), b.st_mtime_ns, b.st_size
        a = cache.get(secid)
        if a and a[0] == c:
            return a[1]
        d = target.read_bytes()
        rows = _parse_candle_rows(json.loads(d.decode("utf-8")).get("rows", []))
        if not rows:
            return None
        e = _h1_source(secid, str(target), hashlib.sha256(d).hexdigest(), rows)
        cache[secid] = c, e
        return e
    except (OSError, ValueError, TypeError, AttributeError):
        return None


def _fetch_iss_h1_pages(secid: str, from_date: str | None = None) -> list[dict[str, Any]] | None:
    base = (
        f"https://iss.moex.com/iss/engines/futures/markets/forts/securities/{secid}"
        "/candles.json?interval=60&iss.meta=off"
    )
    if from_date:
        base = f"{base}&from={from_date}"
    raw_rows: list[dict[str, Any]] = []
    start = 0
    for _ in range(_ISS_MAX_PAGES):
        with urllib.request.urlopen(f"{base}&start={start}", timeout=5) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        candles = payload.get("candles", {})
        cols, data = candles.get("columns", []), candles.get("data", [])
        if not cols or not data:
            return raw_rows or None
        raw_rows.extend(dict(zip(cols, item, strict=False)) for item in data)
        if len(data) < _ISS_CANDLE_PAGE_SIZE:
            return raw_rows
        start += len(data)
    return None


def _download_h1_candles(
    target: Path, secid: str, *, from_date: str | None = None
) -> tuple[dict[str, Any] | None, str | None]:
    try:
        raw_rows = _fetch_iss_h1_pages(secid, from_date=from_date)
        if not raw_rows:
            return None, "no_local_h1_file"
        rows = _parse_candle_rows(raw_rows, non_negative_vol=True)
        if not rows:
            return None, "no_valid_h1_rows"
        target.parent.mkdir(parents=True, exist_ok=True)
        d = json.dumps(
            row_dict(_DOWNLOAD_KEYS, ("iss-candles.v1", secid, 60, raw_rows)), ensure_ascii=False
        ).encode("utf-8")
        target.write_bytes(d)
        return _h1_source(secid, str(target), hashlib.sha256(d).hexdigest(), rows)
    except (OSError, ValueError, TypeError, AttributeError):
        return None, "no_local_h1_file"


def fetch_h1_candles(
    root: Path,
    secid: str,
    cache: dict[str, tuple[tuple[Any, ...], tuple[dict[str, Any] | None, str | None]]],
    attempted: set[str],
    *,
    offline: bool = False,
) -> tuple[dict[str, Any] | None, str | None]:
    target = root / "data/w1/candles/1h" / f"{secid}_1h.json"
    a = _read_local_h1_fallback(target, secid, cache)
    if a is not None:
        return a
    offline = (
        offline or os.environ.get("MOEX_OFFLINE_ONLY") == "1" or "PYTEST_CURRENT_TEST" in os.environ
    )
    if offline or secid in attempted:
        return None, "no_local_h1_file"
    attempted.add(secid)
    return _download_h1_candles(target, secid)


def _decode_bar_series(source: BarSeries, secid: str) -> tuple[dict[str, Any] | None, str | None]:
    if source.schema_version != "iss-candles.v1" or source.interval != 60:
        return None, "invalid_h1_schema_or_interval"
    if source.secid not in (None, secid):
        return None, "secid_mismatch"
    if not source.rows:
        return None, "empty_h1_series"
    rows = _parse_candle_rows(list(source.rows), non_negative_vol=True)
    if not rows:
        return None, "no_valid_h1_rows"
    return _h1_source(secid, source.source_path, source.source_sha256, rows)


def _decode_mart_h1(mart: Any, path: Path, secid: str) -> tuple[dict[str, Any] | None, str | None]:
    source_path, source_sha, meta = mart.series_source(path)
    if meta.get("schema_version") != "iss-candles.v1" or meta.get("interval") != 60:
        return None, "invalid_h1_schema_or_interval"
    if meta.get("secid") not in (None, secid):
        return None, "secid_mismatch"
    columns = mart.candle_columns(path, ("begin", "open", "close", "volume"))
    if not columns["begin"]:
        return None, "empty_h1_series"
    rows = _parse_candle_values(
        zip(
            columns["begin"],
            columns["open"],
            columns["close"],
            columns["volume"],
            strict=True,
        ),
        non_negative_vol=True,
    )
    if not rows:
        return None, "no_valid_h1_rows"
    return _h1_source(secid, source_path, source_sha, rows)


def _read_mart_h1_candles(
    root: Path,
    secid: str,
    cache: dict[str, tuple[tuple[Any, ...], tuple[dict[str, Any] | None, str | None]]],
    *,
    allow_fetch: bool,
) -> tuple[bool, tuple[dict[str, Any] | None, str | None]]:
    mart = active_mart(root)
    if mart is None:
        return False, (None, None)
    key = ("mart_h1", mart.digest, secid)
    cached = cache.get(secid)
    if cached and cached[0] == key:
        result = cached[1]
        if result == (None, "no_local_file") and allow_fetch:
            return True, (None, "no_local_h1_file")
        return True, result
    path, _ = mart.resolve_h1(secid)
    if path is None:
        cache[secid] = key, (None, "no_local_file")
        return True, (None, "no_local_h1_file" if allow_fetch else "no_local_file")
    result = _decode_mart_h1(mart, path, secid)
    cache[secid] = key, result
    return True, result


def read_h1_candles(
    root: Path,
    bar_store: MarketDataStore,
    secid: str,
    cache: dict[str, tuple[tuple[Any, ...], tuple[dict[str, Any] | None, str | None]]],
    attempted: set[str],
    *,
    allow_fetch: bool = True,
    offline: bool = False,
) -> tuple[dict[str, Any] | None, str | None]:
    try:
        handled, mart_result = _read_mart_h1_candles(root, secid, cache, allow_fetch=allow_fetch)
        if handled:
            return mart_result
        path, _ = bar_store.resolve_h1(secid)
        if path is None:
            return (
                fetch_h1_candles(root, secid, cache, attempted, offline=offline)
                if allow_fetch
                else (None, "no_local_file")
            )
        source = bar_store.read(path, columns=("begin", "open", "close", "volume"))
        b = source.cache_key
        a = cache.get(secid)
        if a and a[0] == b:
            return a[1]
        c = _decode_bar_series(source, secid)
        cache[secid] = b, c
        return c
    except DataLakeError:
        return None, "invalid_data"
    except (OSError, TypeError, ValueError):
        return None, "unreadable_h1_series"


def select_h1_source_mode(
    native_common: list[str], native_source: dict[str, Any] | None, native_error: str | None
) -> tuple[bool, dict[str, dict[str, Any]], str | None, float, str, str, str]:
    if len(native_common) >= MIN_H1_CALENDAR_OBSERVATIONS and native_source is not None:
        return (
            True,
            native_source["rows"],
            None,
            MIN_H1_NATIVE_SESSION_VOLUME,
            "native_spread_session_volume",
            "минимум дневного объёма нативного спреда",
            "Сумма объёма свечей нативного календарного спреда за сессию; каждый часовой бар исполним только при достаточном объёме.",
        )
    a = native_error or (
        "native_h1_insufficient_overlap" if native_source else "native_h1_unavailable"
    )
    return (
        False,
        {},
        a,
        MIN_H1_PROXY_LEG_SESSION_VOLUME,
        "matched_near_far_session_volume",
        "минимум суммарных объёмов синхронных баров обеих ног за сессию",
        "Прокси far − near: минимум суммарных объёмов ближней и дальней ноги на синхронных часовых отметках; бар исполним при объёме обеих ног.",
    )
