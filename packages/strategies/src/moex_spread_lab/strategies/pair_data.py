"""Per-session candle volumes and offline ISS history sources for pair datasets.

The funding evidence and the offline screener resolve the same two legs, so the
volume summation rule and the history-cache location live here once.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any

from moex_spread_lab.data import universe as _catalog
from moex_spread_lab.data.iss.catalog import IssHistoryError, fetch_history

from .mart_sources import (
    mart_benchmark_rows_for,
    mart_fetch_history,
    mart_file_available,
    mart_pair_contracts,
)

HISTORY_WINDOWS: dict[str, tuple[str, str]] = _catalog.HISTORY_WINDOWS
PAIRS: tuple[dict[str, str], ...] = _catalog.PAIRS

VolumeMap = dict[str, float | None]


def _offline_only(*_args: Any, **_kwargs: Any) -> Any:
    raise OSError("local screener does not download data; run the documented intake first")


def daily_volumes(rows: Iterable[Mapping[str, Any]]) -> VolumeMap:
    """Sum candle volume per session day; a non-numeric or negative row voids its day."""
    volumes: VolumeMap = {}
    invalid_days: set[str] = set()
    for row in rows:
        begin = row.get("begin")
        if not isinstance(begin, str) or len(begin) < 10:
            continue
        day = begin[:10]
        value = row.get("volume")
        if value is None or isinstance(value, bool):
            invalid_days.add(day)
            continue
        try:
            number = float(value)
        except (TypeError, ValueError, OverflowError):
            invalid_days.add(day)
            continue
        if not math.isfinite(number) or number < 0:
            invalid_days.add(day)
            continue
        volumes[day] = float(volumes.get(day) or 0.0) + number
    for day in invalid_days:
        volumes[day] = None
    return volumes


def daily_volumes_from_columns(begins: Iterable[Any], volumes: Iterable[Any]) -> VolumeMap:
    """Typed mart-column twin of :func:`daily_volumes` for verified candle columns."""
    totals: VolumeMap = {}
    invalid_days: set[str] = set()
    for begin, value in zip(begins, volumes, strict=True):
        if not isinstance(begin, str) or len(begin) < 10:
            continue
        day = begin[:10]
        if value is None or isinstance(value, bool):
            invalid_days.add(day)
            continue
        try:
            number = float(value)
        except (TypeError, ValueError, OverflowError):
            invalid_days.add(day)
            continue
        if not math.isfinite(number) or number < 0:
            invalid_days.add(day)
            continue
        totals[day] = float(totals.get(day) or 0.0) + number
    for day in invalid_days:
        totals[day] = None
    return totals


def history_cache_dir(root: Path, pair_id: str) -> Path:
    folder = _catalog.pair_history_folder(pair_id)
    return root / "data" / folder


def history_source(
    root: Path,
    pair_id: str,
    secid: str,
    *,
    fetch_fn: Callable[..., dict[str, Any]] = fetch_history,
) -> dict[str, Any]:
    """Read one leg's ISS history pages from the pair's offline cache only."""
    start, end = HISTORY_WINDOWS[pair_id]
    cache_dir = history_cache_dir(root, pair_id)
    if fetch_fn is fetch_history:
        mart_res = mart_fetch_history(root, cache_dir, secid, start, end, error=IssHistoryError)
        if mart_res is not None:
            return mart_res
    return fetch_fn(
        secid,
        start,
        end,
        cache_dir=cache_dir,
        delay_seconds=0,
        cache_only=True,
        opener=_offline_only,
    )


__all__ = [
    "HISTORY_WINDOWS",
    "PAIRS",
    "VolumeMap",
    "daily_volumes",
    "history_cache_dir",
    "history_source",
    "mart_benchmark_rows_for",
    "mart_fetch_history",
    "mart_file_available",
    "mart_pair_contracts",
]
