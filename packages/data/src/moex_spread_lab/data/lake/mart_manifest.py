"""Integrity contract for immutable data mart generations."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, cast

import pyarrow as pa
import pyarrow.parquet as pq

from moex_spread_lab.core.w0 import canonical_bytes, sha256_bytes, sha256_file

from .bar_types import DataLakeError
from .mart_ruonia import RUONIA_TABLE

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

_SIGNATURE_LIMIT = 32
_signature_paths: dict[str, tuple[Path, ...]] = {}


def mart_signature(destination: Path) -> MartSignature | None:
    """Detect generation or table changes without scanning source trees."""
    manifest_path = destination / MART_MANIFEST
    if not manifest_path.is_file():
        if destination.exists() or destination.is_symlink():
            raise DataLakeError("active data mart is incomplete")
        return None
    try:
        paths = _signature_paths.get(str(destination))
        if paths is None:
            paths = (manifest_path, *(destination / name for name in TABLE_FILES))
            if len(_signature_paths) >= _SIGNATURE_LIMIT:
                _signature_paths.clear()
            _signature_paths[str(destination)] = paths
        stats = [path.stat() for path in paths]
        optional = destination / RUONIA_TABLE
        if optional.is_file():
            stats.append(optional.stat())
        return tuple(
            (stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size)
            for stat in stats
        )
    except OSError as exc:
        raise DataLakeError(f"active data mart is incomplete: {exc}") from exc


def _verified_table_list(manifest: dict[str, Any]) -> dict[str, Any]:
    tables: object = manifest["tables"]
    if not isinstance(tables, dict):
        raise ValueError("invalid mart table list")
    typed = cast("dict[str, Any]", tables)
    if set(typed) not in (set(TABLE_FILES), set(TABLE_FILES) | {RUONIA_TABLE}):
        raise ValueError("invalid mart table list")
    if RUONIA_TABLE in typed:
        digest = manifest.get("ruonia_input_sha256")
        if "ruonia_input_sha256" not in manifest or (
            digest is not None
            and (not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest))
        ):
            raise ValueError("invalid RUONIA provenance")
    elif "ruonia_input_sha256" in manifest:
        raise ValueError("RUONIA table missing from manifest")
    return typed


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
        tables = _verified_table_list(manifest)
        for name in tables:
            if sha256_file(destination / name) != tables[name]:
                raise ValueError(f"invalid mart table hash: {name}")
            cast(Any, pq.ParquetFile)(destination / name)
        return manifest
    except (OSError, ValueError, KeyError, TypeError, pa.ArrowException) as exc:
        raise DataLakeError(f"invalid data mart: {exc}") from exc
