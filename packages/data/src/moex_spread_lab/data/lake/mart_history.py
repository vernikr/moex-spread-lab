"""Columnar ISS history snapshots for an immutable data-mart generation."""

from __future__ import annotations

import math
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any, cast
from urllib.parse import parse_qs, urlsplit

import pyarrow as pa

from ..iss.history_eligibility import HistoryPageSnapshot, iter_history_page_snapshots
from ..iss.iss_http import parse_history_total
from .bar_types import DataLakeError

HISTORY_FIELDS: dict[str, pa.DataType] = {
    "BOARDID": pa.string(),
    "TRADEDATE": pa.string(),
    "SECID": pa.string(),
    "ASSETCODE": pa.string(),
    "OPEN": pa.float64(),
    "LOW": pa.float64(),
    "HIGH": pa.float64(),
    "CLOSE": pa.float64(),
    "SETTLEPRICE": pa.float64(),
    "SWAPRATE": pa.float64(),
    "OPENPOSITION": pa.int64(),
    "VALUE": pa.float64(),
    "VOLUME": pa.int64(),
    "WAPRICE": pa.float64(),
    "NUMTRADES": pa.int64(),
}
HISTORY_SCHEMA = pa.schema(
    [
        pa.field("page", pa.string(), nullable=False),
        pa.field("row_index", pa.int32(), nullable=False),
    ]
    + [pa.field(key, typ) for key, typ in HISTORY_FIELDS.items()]
)
PAGE_SCHEMA = pa.schema(
    [
        pa.field("page", pa.string(), nullable=False),
        pa.field("sha256", pa.string(), nullable=False),
        pa.field("url", pa.string()),
        pa.field("cached_at", pa.string()),
        pa.field("raw_response_sha256", pa.string()),
        pa.field("eligible", pa.bool_(), nullable=False),
        pa.field("columns", pa.list_(pa.string()), nullable=False),
        pa.field("row_count", pa.int64(), nullable=False),
        pa.field("cursor_total", pa.int64()),
        pa.field("cursor_index", pa.int64()),
    ]
)


def _history(page: dict[str, Any], path: Path) -> tuple[list[str], list[list[Any]]]:
    payload: object = page.get("payload")
    history: object = (
        cast("dict[str, Any]", payload).get("history") if isinstance(payload, dict) else None
    )
    if not isinstance(history, dict):
        raise DataLakeError(f"missing ISS history payload: {path}")
    document = cast("dict[str, Any]", history)
    raw_columns: object = document.get("columns")
    raw_rows: object = document.get("data")
    if not isinstance(raw_columns, list) or not isinstance(raw_rows, list):
        raise DataLakeError(f"invalid ISS history table: {path}")
    columns = cast("list[Any]", raw_columns)
    rows = cast("list[Any]", raw_rows)
    if (
        any(not isinstance(col, str) or col not in HISTORY_FIELDS for col in columns)
        or len(columns) != len(set(columns))
        or any(
            not isinstance(row, list) or len(cast("list[Any]", row)) != len(columns) for row in rows
        )
    ):
        raise DataLakeError(f"invalid ISS history table: {path}")
    return cast("list[str]", columns), cast("list[list[Any]]", rows)


def _validate_row(columns: list[str], row: list[Any], path: Path) -> None:
    for column, value in zip(columns, row, strict=True):
        if value is None:
            continue
        typ = HISTORY_FIELDS[column]
        if pa.types.is_string(typ):
            valid = isinstance(value, str)
        elif isinstance(value, bool) or not isinstance(value, (int, float)):
            valid = False
        elif pa.types.is_integer(typ):
            valid = math.isfinite(value) and int(value) == value and -(2**63) <= value < 2**63
        else:
            valid = math.isfinite(value)
        if not valid:
            raise DataLakeError(f"invalid ISS history {column}: {path}")


def _snapshots(directories: Iterable[Path]) -> Iterator[HistoryPageSnapshot]:
    try:
        yield from iter_history_page_snapshots(directories)
    except (OSError, ValueError) as exc:
        raise DataLakeError(f"cannot read ISS history cache: {exc}") from exc


def history_tables(
    root: Path, directories: Iterable[Path], *, page_prefix: str = ""
) -> tuple[pa.Table, pa.Table]:
    """Read cache pages once, keeping eligibility and row order for replay."""
    pages: list[dict[str, Any]] = []
    rows: list[dict[str, Any]] = []
    for snapshot in _snapshots(directories):
        columns, raw_rows = _history(snapshot.page, snapshot.path)
        for row in raw_rows:
            _validate_row(columns, row, snapshot.path)
        relative = page_prefix + snapshot.path.relative_to(root).as_posix()
        total = index = None
        try:
            url = snapshot.page.get("url")
            if not isinstance(url, str):
                raise ValueError("missing history URL")
            starts = parse_qs(urlsplit(url).query).get("start", ["0"])
            index = int(starts[0])
            total = parse_history_total(snapshot.page["payload"], DataLakeError, index)
        except (KeyError, TypeError, ValueError):
            # Retain unverified legacy pages for provenance, never as completeness proof.
            total = index = None
        pages.append(
            {
                "page": relative,
                "sha256": snapshot.sha256,
                "url": snapshot.page.get("url"),
                "cached_at": snapshot.page.get("cached_at"),
                "raw_response_sha256": snapshot.page.get("raw_response_sha256"),
                "eligible": snapshot.eligible,
                "columns": columns,
                "row_count": len(raw_rows) if snapshot.eligible else 0,
                "cursor_total": total,
                "cursor_index": index,
            }
        )
        if snapshot.eligible:
            rows.extend(
                {"page": relative, "row_index": i, **dict(zip(columns, row, strict=True))}
                for i, row in enumerate(raw_rows)
            )
    try:
        return (
            cast("pa.Table", cast(Any, pa.Table).from_pylist(pages, schema=PAGE_SCHEMA)),
            cast("pa.Table", cast(Any, pa.Table).from_pylist(rows, schema=HISTORY_SCHEMA)),
        )
    except (pa.ArrowException, TypeError, ValueError, OverflowError) as exc:
        raise DataLakeError(f"invalid ISS history values: {exc}") from exc
