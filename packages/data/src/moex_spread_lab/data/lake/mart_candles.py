"""Validated columnar candle conversion for the offline data mart."""

from __future__ import annotations

import math
from collections.abc import Iterable
from pathlib import Path
from typing import Any, cast

import pyarrow as pa

from .bar_types import BarSeries, DataLakeError
from .legacy_series import LegacyJsonBarStore

CANDLE_FIELDS: dict[str, pa.DataType] = {
    "begin": pa.string(),
    "end": pa.string(),
    "open": pa.float64(),
    "high": pa.float64(),
    "low": pa.float64(),
    "close": pa.float64(),
    "value": pa.float64(),
    "volume": pa.int64(),
    "interval": pa.int64(),
    "secid": pa.string(),
    "timeframe": pa.string(),
    "price_proxy": pa.float64(),
    "price_proxy_kind": pa.string(),
    "price_proxy_assumption": pa.string(),
}
SOURCE_FIELDS = ("url", "received_at", "raw_response_sha256")
CANDLE_SCHEMA = pa.schema(
    [
        pa.field("series", pa.string(), nullable=False),
        pa.field("row_index", pa.int32(), nullable=False),
        pa.field("present", pa.list_(pa.string()), nullable=False),
        pa.field("source_present", pa.list_(pa.string())),
        pa.field("price_proxy_text", pa.string()),
    ]
    + [pa.field(name, typ) for name, typ in CANDLE_FIELDS.items()]
    + [pa.field("source_" + name, pa.string()) for name in SOURCE_FIELDS]
)


def _number(name: str, value: Any, path: Path) -> None:
    if value is None and name != "close":
        return
    if name == "price_proxy" and isinstance(value, str):
        try:
            value = float(value)
        except ValueError as exc:
            raise DataLakeError(f"invalid candle {name}: {path}") from exc
    if isinstance(value, bool) or not isinstance(value, (float, int)):
        raise DataLakeError(f"invalid candle {name}: {path}")
    try:
        finite = math.isfinite(value)
    except OverflowError as exc:
        raise DataLakeError(f"invalid candle {name}: {path}") from exc
    if not finite or (
        name in {"volume", "interval"} and (int(value) != value or not -(2**63) <= value < 2**63)
    ):
        raise DataLakeError(f"invalid candle {name}: {path}")


def _source_columns(value: Any, path: Path) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise DataLakeError(f"invalid candle source: {path}")
    source = cast("dict[str, Any]", value)
    if set(source) - set(SOURCE_FIELDS) or any(
        v is not None and not isinstance(v, str) for v in source.values()
    ):
        raise DataLakeError(f"invalid candle source: {path}")
    return {"source_present": list(source), **{"source_" + k: v for k, v in source.items()}}


def _validate_row(row: dict[str, Any], path: Path) -> None:
    if set(row) - set(CANDLE_FIELDS) - {"source"}:
        raise DataLakeError(f"unknown candle fields: {path}")
    for name in ("begin", "end"):
        if not isinstance(row.get(name), str) or not row[name]:
            raise DataLakeError(f"invalid candle {name}: {path}")
    _number("close", row.get("close"), path)
    for name, value in row.items():
        if name == "source":
            continue
        if pa.types.is_string(CANDLE_FIELDS[name]):
            if value is not None and not isinstance(value, str):
                raise DataLakeError(f"invalid candle {name}: {path}")
        else:
            _number(name, value, path)


def _row(row: dict[str, Any], index: int, series: str, path: Path) -> dict[str, Any]:
    _validate_row(row, path)
    result: dict[str, Any] = {"series": series, "row_index": index, "present": list(row)}
    result.update({k: v for k, v in row.items() if k != "source"})
    if isinstance(result.get("price_proxy"), str):
        result["price_proxy_text"] = result.pop("price_proxy")
    result.update(_source_columns(row.get("source"), path))
    return result


def candle_table(root: Path, paths: Iterable[Path]) -> tuple[list[dict[str, Any]], pa.Table]:
    """Read each legacy candle file once and preserve its row keys and metadata."""
    records: list[dict[str, Any]] = []
    rows: list[dict[str, Any]] = []
    store = LegacyJsonBarStore()
    for path in sorted(paths):
        rel = path.relative_to(root).as_posix()
        series = store.read(path)
        if not series.rows:
            raise DataLakeError(f"empty candle series: {path}")
        if any(
            str(left.get("begin", "")) >= str(right.get("begin", ""))
            for left, right in zip(series.rows, series.rows[1:], strict=False)
        ):
            raise DataLakeError(f"unordered candle series: {path}")
        rows.extend(_row(row, i, rel, path) for i, row in enumerate(series.rows))
        records.append(
            {
                "path": rel,
                "sha256": series.source_sha256,
                "metadata": series.metadata,
                "row_count": len(series.rows),
            }
        )
    try:
        return records, cast(
            "pa.Table", cast(Any, pa.Table).from_pylist(rows, schema=CANDLE_SCHEMA)
        )
    except (pa.ArrowException, TypeError, ValueError, OverflowError) as exc:
        raise DataLakeError(f"invalid candle values: {exc}") from exc


def restore_candle_row(row: dict[str, Any]) -> dict[str, Any]:
    """Restore sparse legacy keys from the typed record."""
    result = {name: row[name] for name in row["present"] if name != "source"}
    if "price_proxy" in result and row["price_proxy_text"] is not None:
        result["price_proxy"] = row["price_proxy_text"]
    if "source" in row["present"]:
        present = row["source_present"]
        result["source"] = None if present is None else {k: row["source_" + k] for k in present}
    return result


def candle_series(
    root: Path, record: dict[str, Any], rows: list[dict[str, Any]], digest: str
) -> BarSeries:
    meta = record["metadata"]
    return BarSeries(
        schema_version=meta["schema_version"],
        secid=meta.get("secid"),
        interval=meta.get("interval"),
        timeframe=meta.get("timeframe"),
        rows=tuple(restore_candle_row(row) for row in rows),
        source_path=str(root / record["path"]),
        source_sha256=record["sha256"],
        backend="mart",
        cache_key=("mart", digest, record["path"]),
        metadata=meta,
    )
