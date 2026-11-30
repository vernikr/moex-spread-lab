"""Validated RUONIA snapshots for immutable mart generations."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, cast

import pyarrow as pa

from moex_spread_lab.core.w0 import sha256_bytes

from .bar_types import DataLakeError

RUONIA_TABLE = "ruonia.parquet"
RUONIA_SCHEMA = pa.schema(
    [pa.field("date", pa.string(), nullable=False), pa.field("rate", pa.float64(), nullable=False)]
)


def ruonia_table(path: Path) -> tuple[str | None, pa.Table]:
    """Pin the raw source and convert its rates without inventing missing values."""
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return None, cast("pa.Table", cast(Any, pa.Table).from_pylist([], schema=RUONIA_SCHEMA))
    except OSError as exc:
        raise DataLakeError(f"cannot read RUONIA cache: {exc}") from exc
    try:
        document: Any = json.loads(raw)
        rows: Any = document["rows"]
        if not isinstance(rows, list):
            raise ValueError("rows must be a list")
        values: list[dict[str, Any]] = []
        for row in cast("list[dict[str, Any]]", rows):
            rate = float(row["rate"])
            if not math.isfinite(rate):
                raise ValueError("non-finite RUONIA rate")
            values.append({"date": str(row["date"]), "rate": rate})
        table = cast("pa.Table", cast(Any, pa.Table).from_pylist(values, schema=RUONIA_SCHEMA))
    except (ValueError, TypeError, KeyError, OverflowError, pa.ArrowException) as exc:
        raise DataLakeError(f"invalid RUONIA cache: {exc}") from exc
    return sha256_bytes(raw), table
