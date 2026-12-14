"""Shared calendar mechanics and scan constants."""

from __future__ import annotations

import math
from array import array
from collections.abc import Mapping
from datetime import date, datetime
from typing import Any

from moex_spread_lab.core.constants import DEFAULT_MEAN_REVERSION_WINDOW
from moex_spread_lab.core.contracts import CompatibilityVerdict, WindowSnapshot

CALENDAR_FILLS: tuple[tuple[str, int, str], ...] = (
    ("reference_same_bar", 0, "close"),
    ("next_close", 1, "close"),
    ("next_open", 1, "open"),
)
ZSCORE_CALENDAR_OPTIONS: dict[str, dict[str, int]] = {
    "quarterly": {
        "window": DEFAULT_MEAN_REVERSION_WINDOW,
        "max_hold_days": 30,
        "close_before": 7,
    },
    "monthly": {
        "window": DEFAULT_MEAN_REVERSION_WINDOW,
        "max_hold_days": 10,
        "close_before": 3,
    },
}
_EPOCH_DT = datetime(1970, 1, 1)
_EPOCH_DATE = date(1970, 1, 1)
CALENDAR_EXIT_REASONS = ("z_reverted", "max_hold", "near_expiry_buffer", "end_of_window")


def calendar_price(row: Mapping[str, Any], fill: str) -> float:
    return float(row["open_spread"] if fill == "open" else row["spread"])


def make_calendar_trade(
    entry: Mapping[str, Any],
    exit_row: Mapping[str, Any],
    direction: int,
    fill: str,
    reason: str,
    signal_info: tuple[str, Mapping[str, Any], float],
) -> dict[str, Any]:
    signal_kind, signal_row, signal_value = signal_info
    exit_fill = "close" if reason == "end_of_window" else fill
    return {
        "entry": entry,
        "exit": exit_row,
        "direction": direction,
        "reason": reason,
        "entry_price": calendar_price(entry, fill),
        "exit_price": calendar_price(exit_row, exit_fill),
        "signal": {"kind": signal_kind, "date": signal_row["date"], "value": signal_value},
    }


def elapsed_calendar_days(start: str, end: str) -> float:
    if "T" in start or "T" in end:
        left = datetime.fromisoformat(str(start).replace("Z", ""))
        right = datetime.fromisoformat(str(end).replace("Z", ""))
        return (right - left).total_seconds() / 86400
    return float((date.fromisoformat(str(end)[:10]) - date.fromisoformat(str(start)[:10])).days)


def row_ts_days(raw_date: Any) -> float:
    value = str(raw_date)
    if "T" in value:
        return (
            datetime.fromisoformat(value.replace("Z", "")) - _EPOCH_DT
        ).total_seconds() / 86400.0
    return float((date.fromisoformat(value[:10]) - _EPOCH_DATE).days)


def _build_calendar_buffers(rows: list[dict[str, Any]]) -> tuple[Any, ...]:
    n = len(rows)
    spreads, dev_pp, ts_days = array("d"), array("d"), array("d")
    dte, sig_el, ent_el, ext_el = array("i"), array("B"), array("B"), array("B")
    elig_pref = array("i", [0] * (n + 1))
    acc = 0
    for idx, row in enumerate(rows):
        spreads.append(float(row["spread"]))
        dev_pp.append(float(row.get("dev_pp", math.nan)))
        ts_days.append(row_ts_days(row["date"]))
        dte.append(int(row["days_to_near_expiry"]))
        signal_flag = int(bool(row.get("signal_eligible", True)))
        sig_el.append(signal_flag)
        ent_el.append(int(bool(row.get("entry_eligible", True))))
        ext_el.append(int(bool(row.get("exit_eligible", True))))
        acc += signal_flag
        elig_pref[idx + 1] = acc
    return spreads, dev_pp, ts_days, dte, sig_el, ent_el, ext_el, elig_pref


def calendar_row_buffers(
    rows: list[dict[str, Any]],
    *,
    z_cache: dict[Any, Any] | None = None,
    z_cache_key: Any = None,
) -> tuple[Any, ...]:
    """Build typed C-contiguous column arrays for fast calendar strategy scans."""
    if z_cache is not None and z_cache_key is not None:
        cache_key = ("_cols", z_cache_key)
        if cache_key in z_cache:
            return z_cache[cache_key]
        cols = _build_calendar_buffers(rows)
        z_cache[cache_key] = cols
        return cols
    return _build_calendar_buffers(rows)


def check_calendar_observations(
    window: WindowSnapshot,
) -> tuple[CompatibilityVerdict | None, list[dict[str, Any]]]:
    """Require priced observations; entry-volume policy belongs to accounting."""
    priced: list[dict[str, Any]] = []
    for row in window.rows:
        value = row.get("spread")
        if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
            priced.append(row)
    if len(priced) < 2:
        return CompatibilityVerdict(False, "fewer than two priced calendar observations"), []
    return None, priced


__all__ = [
    "CALENDAR_EXIT_REASONS",
    "CALENDAR_FILLS",
    "ZSCORE_CALENDAR_OPTIONS",
    "calendar_price",
    "calendar_row_buffers",
    "check_calendar_observations",
    "elapsed_calendar_days",
    "make_calendar_trade",
    "row_ts_days",
]
