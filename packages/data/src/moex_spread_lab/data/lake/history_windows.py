"""Funding-history query windows: planned by a refresh, published with its generation (#459).

The start of a window is static (`universe.HISTORY_WINDOWS`). The end is the
static end, extended to the refresh horizon (`as_of`, default today) for pairs
whose legs have not expired yet, and frozen at the earliest leg expiry once
they have. Expired pairs therefore keep their historical query identity and
cached pages, while active pairs include every session up to the refresh date.

Offline readers never use the wall clock: they read the windows published in
`data/w1/history-requirements.json` by the refresh that built the active
generation, and fall back to the static windows for generations that predate
this field.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from datetime import date
from pathlib import Path
from typing import Any, cast

from moex_spread_lab.core.history_support import supported_day
from moex_spread_lab.data import universe

from .bar_types import DataLakeError

HISTORY_REQUIREMENTS = "data/w1/history-requirements.json"
REQUIREMENTS_SCHEMA = "msl.history-requirements.v1"

# Single-entry memo keyed by the (small) requirements document bytes: no stat races.
_published: dict[bytes, dict[str, tuple[str, str]]] = {}


def planned_windows(segments: Iterable[Mapping[str, Any]]) -> dict[str, tuple[str, str]]:
    """Window per funded pair of a refresh plan.

    `window_till` of a segment is `min(as_of, leg expiries)` (`pair_window`), so
    `max(static_end, window_till)` grows with the horizon only until expiry.
    """
    windows: dict[str, tuple[str, str]] = {}
    for seg in segments:
        if seg["near"] not in universe.PERPETUAL_HISTORY_STARTS:
            continue
        # Raw prices may still be retained, but a wholly unsupported pair must
        # not require an otherwise unused funding-history query for refresh.
        till = seg.get("window_till")
        if till and not supported_day(seg["near"], till):
            continue
        first, last = universe.HISTORY_WINDOWS[seg["pair_id"]]
        windows[seg["pair_id"]] = (first, max(last, till or last))
    return windows


def _iso(value: object) -> str:
    if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
        raise DataLakeError("invalid history requirements window")
    return value


def _query_keys(queries: list[object]) -> set[tuple[object, ...]]:
    keys: set[tuple[object, ...]] = set()
    for item in queries:
        if isinstance(item, dict):
            query = cast(dict[str, Any], item)
            keys.add(tuple(query.get(field) for field in ("folder", "secid", "from", "till")))
    return keys


def decode_requirements(raw: bytes) -> dict[str, Any]:
    value: object = json.loads(raw)
    if not isinstance(value, dict):
        raise DataLakeError("invalid history requirements")
    document = cast(dict[str, Any], value)
    if document.get("schema_version") != REQUIREMENTS_SCHEMA:
        raise DataLakeError("invalid history requirements")
    return document


def document_windows(document: dict[str, Any]) -> dict[str, tuple[str, str]]:
    raw: object = document.get("windows", {})
    queries: object = document.get("queries")
    if not isinstance(raw, dict) or not isinstance(queries, list):
        raise DataLakeError("invalid history requirements")
    known = _query_keys(cast(list[object], queries))
    windows: dict[str, tuple[str, str]] = {}
    for pair_id, value in cast(dict[str, Any], raw).items():
        if pair_id not in universe.HISTORY_WINDOWS or not isinstance(value, list):
            raise DataLakeError("invalid history requirements window")
        first, till = (_iso(item) for item in cast(list[object], value))
        static_first, static_till = universe.HISTORY_WINDOWS[pair_id]
        near = pair_id.split("/", 1)[0]
        folder = universe.pair_history_folder(pair_id)
        if first != static_first or till < static_till or (folder, near, first, till) not in known:
            raise DataLakeError("history requirements window does not match its queries")
        windows[pair_id] = (first, till)
    return windows


def published_windows(root: Path) -> dict[str, tuple[str, str]]:
    """Validated windows of the active generation; empty when none were published."""
    try:
        raw = (root / HISTORY_REQUIREMENTS).read_bytes()
    except FileNotFoundError:
        return {}
    if raw in _published:
        return dict(_published[raw])
    windows = document_windows(decode_requirements(raw))
    _published.clear()
    _published[raw] = windows
    return dict(windows)


def history_window(root: Path, pair_id: str) -> tuple[str, str]:
    """Query window an offline reader must use for `pair_id` in the active generation."""
    return published_windows(root).get(pair_id) or universe.HISTORY_WINDOWS[pair_id]


__all__ = [
    "HISTORY_REQUIREMENTS",
    "REQUIREMENTS_SCHEMA",
    "document_windows",
    "history_window",
    "planned_windows",
    "published_windows",
]
