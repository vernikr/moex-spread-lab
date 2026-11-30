"""Construct and verify an immutable, offline data-mart candidate."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

import pyarrow as pa
import pyarrow.parquet as pq

from moex_spread_lab.core.w0 import (
    canonical_bytes,
    sha256_bytes,
    sha256_file,
    validate_contract_terms,
)

from .bar_types import DataLakeError
from .contract_refresh import CURRENT, HISTORICAL, read_terms
from .inputs_manifest import INPUTS_MANIFEST_SCHEMA, manifest_path, resolve_candle_source
from .io import atomic_write_json
from .mart_benchmark import benchmark_table
from .mart_candles import candle_table
from .mart_history import history_tables

MART_SCHEMA = "msl.data-mart.v1"
MART_MANIFEST = "mart-manifest.json"
HISTORY_DIRS = ("spread-history-cache", "carry-history-cache", "carry-screen-history-cache")
TABLE_FILES = (
    "candles.parquet",
    "history-pages.parquet",
    "history.parquet",
    "contracts.parquet",
    "benchmark.parquet",
)


def _load_manifest(root: Path) -> dict[str, Any]:
    try:
        value: object = json.loads(manifest_path(root).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise DataLakeError("missing or corrupt inputs manifest") from exc
    if not isinstance(value, dict):
        raise DataLakeError("invalid inputs manifest")
    manifest = cast("dict[str, Any]", value)
    expected = manifest.get("manifest_sha256")
    body = {k: v for k, v in manifest.items() if k != "manifest_sha256"}
    if manifest.get("schema_version") != INPUTS_MANIFEST_SCHEMA or expected != sha256_bytes(
        canonical_bytes(body)
    ):
        raise DataLakeError("invalid inputs manifest digest")
    return manifest


def _contracts(root: Path, manifest: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, str]]:
    paths = (CURRENT, HISTORICAL)
    try:
        hashes = {path: sha256_file(root / path) for path in paths}
        terms = read_terms(root)
        pairs = manifest["pairs"]
        if not isinstance(pairs, dict):
            raise ValueError("invalid pairs")
        pairs = cast("dict[str, dict[str, dict[str, Any]]]", pairs)
        entries = [entry for timeframes in pairs.values() for entry in timeframes.values()]
        required = [entry for entry in entries if entry["status"] != "not_applicable"]
        if not required or any(entry["status"] != "complete" for entry in required):
            raise ValueError("incomplete pair coverage")
        secids = sorted({str(entry[leg]) for entry in required for leg in ("near", "far")})
        if manifest.get("contracts_sha256") != sha256_bytes(canonical_bytes(terms)):
            raise ValueError("contract input digest differs from manifest")
        result = [validate_contract_terms(secid, terms.get(secid)) for secid in secids]
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise DataLakeError(f"invalid required contract terms: {exc}") from exc
    return result, hashes


def _candle_paths(root: Path) -> list[Path]:
    paths: list[Path] = []
    for folder in ("candles", "candles-screen", "candles/1h"):
        directory = root / "data/w1" / folder
        paths.extend(path for tf in ("1d", "1h") for path in directory.glob(f"*_{tf}.json"))
    if not paths:
        raise DataLakeError("no candle inputs")
    return sorted(paths)


def _verify_pair_source(root: Path, entry: dict[str, Any], by_path: dict[str, str]) -> None:
    hashes: dict[str, str] = {}
    for leg in ("near", "far"):
        path = resolve_candle_source(root, entry[leg], entry["timeframe"])
        if path is None:
            raise DataLakeError("required candle source is missing")
        try:
            hashes[leg] = by_path[path.relative_to(root).as_posix()]
        except (ValueError, KeyError) as exc:
            raise DataLakeError("required candle source is not in mart") from exc
    if sha256_bytes(canonical_bytes(hashes)) != entry["sha256"]:
        raise DataLakeError("candle source digest differs from manifest")


def _verify_pair_sources(
    root: Path, manifest: dict[str, Any], series: list[dict[str, Any]]
) -> None:
    by_path = {item["path"]: item["sha256"] for item in series}
    for timeframes in manifest["pairs"].values():
        for entry in timeframes.values():
            if entry["status"] != "not_applicable":
                _verify_pair_source(root, entry, by_path)


def _table(rows: list[dict[str, Any]]) -> pa.Table:
    try:
        return cast("pa.Table", cast(Any, pa.Table).from_pylist(rows))
    except (pa.ArrowException, ValueError, TypeError, OverflowError) as exc:
        raise DataLakeError(f"cannot encode contract terms: {exc}") from exc


def _write_tables(destination: Path, tables: dict[str, pa.Table]) -> dict[str, str]:
    result: dict[str, str] = {}
    for filename, table in tables.items():
        path = destination / filename
        cast(Any, pq.write_table)(table, path, compression="zstd", version="2.6")
        result[filename] = sha256_file(path)
    return result


def build_mart(root: Path, destination: Path, *, shared_root: Path | None = None) -> dict[str, Any]:
    """Build a new candidate only; the caller controls atomic activation."""
    shared = root if shared_root is None else shared_root
    manifest = _load_manifest(root)
    contracts, contract_hashes = _contracts(root, manifest)
    directories = [shared / "data" / name for name in HISTORY_DIRS]
    if any(not path.is_dir() for path in directories):
        raise DataLakeError("missing history cache directory")
    series, candles = candle_table(root, _candle_paths(root))
    _verify_pair_sources(root, manifest, series)
    pages, history = history_tables(shared, directories)
    benchmark_hash, benchmark = benchmark_table(shared / "data/benchmark/lqdt-lineage.json")
    destination.mkdir(parents=True, exist_ok=False)
    tables = {
        "candles.parquet": candles,
        "history-pages.parquet": pages,
        "history.parquet": history,
        "contracts.parquet": _table(contracts),
        "benchmark.parquet": benchmark,
    }
    body = {
        "schema_version": MART_SCHEMA,
        "inputs_manifest_sha256": manifest["manifest_sha256"],
        "contract_input_sha256": contract_hashes,
        "benchmark_input_sha256": benchmark_hash,
        "candle_series": series,
        "tables": _write_tables(destination, tables),
    }
    result = {**body, "mart_sha256": sha256_bytes(canonical_bytes(body))}
    atomic_write_json(destination / MART_MANIFEST, result)
    verify_mart(destination)
    return result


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
