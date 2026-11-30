"""Integrity contract for immutable data mart generations."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

import pyarrow as pa
import pyarrow.parquet as pq

from moex_spread_lab.core.w0 import canonical_bytes, sha256_bytes, sha256_file

from .bar_types import DataLakeError

MART_SCHEMA = "msl.data-mart.v1"
MART_MANIFEST = "mart-manifest.json"
TABLE_FILES = (
    "candles.parquet",
    "history-pages.parquet",
    "history.parquet",
    "contracts.parquet",
    "benchmark.parquet",
)


type MartSignature = tuple[tuple[int, int, int, int, int], ...]


def mart_signature(destination: Path) -> MartSignature | None:
    """Detect generation or table changes without scanning source trees."""
    if not (destination / MART_MANIFEST).is_file():
        if destination.exists() or destination.is_symlink():
            raise DataLakeError("active data mart is incomplete")
        return None
    try:
        return tuple(
            (stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size)
            for name in (MART_MANIFEST, *TABLE_FILES)
            for stat in ((destination / name).stat(),)
        )
    except OSError as exc:
        raise DataLakeError(f"active data mart is incomplete: {exc}") from exc


def verify_mart(destination: Path) -> dict[str, Any]:
    """Verify the canonical manifest and all immutable table checksums."""
    try:
        value: object = json.loads((destination / MART_MANIFEST).read_text(encoding="utf-8"))
        if not isinstance(value, dict):
            raise ValueError("manifest is not an object")
        manifest = cast("dict[str, Any]", value)
        digest = manifest.get("mart_sha256")
        body = {key: val for key, val in manifest.items() if key != "mart_sha256"}
        if manifest.get("schema_version") != MART_SCHEMA or digest != sha256_bytes(
            canonical_bytes(body)
        ):
            raise ValueError("invalid mart manifest digest")
        tables = manifest["tables"]
        if not isinstance(tables, dict):
            raise ValueError("invalid mart table list")
        tables = cast("dict[str, Any]", tables)
        if set(tables) != set(TABLE_FILES):
            raise ValueError("invalid mart table list")
        for name in TABLE_FILES:
            if sha256_file(destination / name) != tables[name]:
                raise ValueError(f"invalid mart table hash: {name}")
            cast(Any, pq.ParquetFile)(destination / name)
        return manifest
    except (OSError, ValueError, KeyError, TypeError, pa.ArrowException) as exc:
        raise DataLakeError(f"invalid data mart: {exc}") from exc
