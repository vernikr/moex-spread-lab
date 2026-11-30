"""Validated columnar representation of A-07 benchmark marks."""

from __future__ import annotations

import hashlib
import json
import math
from datetime import date
from pathlib import Path
from typing import Any, cast

import pyarrow as pa

from .bar_types import DataLakeError

BENCHMARK_SCHEMA = pa.schema(
    [
        pa.field("date", pa.string(), nullable=False),
        pa.field("price", pa.float64(), nullable=False),
        pa.field("source_kind", pa.string(), nullable=False),
        pa.field("source_ticker", pa.string(), nullable=False),
    ]
)


def _validate_mark(item: Any, previous: str, path: Path) -> dict[str, Any]:
    if not isinstance(item, dict):
        raise DataLakeError(f"invalid benchmark mark: {path}")
    row = cast("dict[str, Any]", item)
    day, price = row.get("date"), row.get("price")
    if not isinstance(day, str) or not isinstance(price, (int, float)) or isinstance(price, bool):
        raise DataLakeError(f"invalid benchmark mark: {path}")
    try:
        if (
            date.fromisoformat(day).isoformat() != day
            or day <= previous
            or not math.isfinite(price)
            or price <= 0
        ):
            raise ValueError
    except (ValueError, OverflowError) as exc:
        raise DataLakeError(f"invalid benchmark mark: {path}") from exc
    if set(row) != {"date", "price", "source_kind", "source_ticker"} or any(
        not isinstance(row.get(k), str) or not row[k] for k in ("source_kind", "source_ticker")
    ):
        raise DataLakeError(f"invalid benchmark lineage provenance: {path}")
    return row


def benchmark_table(path: Path) -> tuple[str, pa.Table]:
    """Validate and convert an observed/proxy lineage without inventing marks."""
    try:
        raw = path.read_bytes()
        value: object = json.loads(raw)
    except (OSError, ValueError) as exc:
        raise DataLakeError(f"cannot read benchmark lineage: {path}") from exc
    if not isinstance(value, dict):
        raise DataLakeError(f"invalid benchmark lineage: {path}")
    document = cast("dict[str, Any]", value)
    rows: object = document.get("rows")
    if (
        document.get("schema_version") != "lqdt-lineage.v1"
        or not isinstance(rows, list)
        or not rows
    ):
        raise DataLakeError(f"invalid benchmark lineage rows: {path}")
    result: list[dict[str, Any]] = []
    previous = ""
    for item in cast("list[Any]", rows):
        row = _validate_mark(item, previous, path)
        result.append(row)
        previous = row["date"]
    try:
        table = cast("pa.Table", cast(Any, pa.Table).from_pylist(result, schema=BENCHMARK_SCHEMA))
    except (pa.ArrowException, ValueError, TypeError, OverflowError) as exc:
        raise DataLakeError(f"invalid benchmark values: {path}") from exc
    return hashlib.sha256(raw).hexdigest(), table


def benchmark_marks(table: pa.Table) -> tuple[list[str], dict[str, float]]:
    """Return the same ordered date axis and mark map as the legacy proof reader."""
    dates = cast("list[str]", cast(Any, table.column("date")).to_pylist())
    prices = cast("list[float]", cast(Any, table.column("price")).to_pylist())
    return dates, dict(zip(dates, prices, strict=True))
