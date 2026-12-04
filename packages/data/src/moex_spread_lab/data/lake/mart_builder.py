"""Construct and verify an immutable, offline data-mart candidate."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

import pyarrow as pa
import pyarrow.parquet as pq

from moex_spread_lab.core.constants import (
    REFRESH_PCT_MART_CANDLES,
    REFRESH_PCT_MART_HISTORY,
    REFRESH_PCT_VERIFY_MART,
)
from moex_spread_lab.core.w0 import (
    canonical_bytes,
    sha256_bytes,
    sha256_file,
    validate_contract_terms,
)

from .bar_types import DataLakeError
from .contract_refresh import CURRENT, HISTORICAL, read_terms
from .history_refresh import (
    HISTORY_GENERATION,
    history_requirements_digest,
    validate_required_history,
)
from .history_reuse import read_views, validate_view
from .inputs_manifest import INPUTS_MANIFEST_SCHEMA, manifest_path, resolve_candle_source
from .io import atomic_write_json
from .mart_benchmark import benchmark_table
from .mart_candles import candle_table
from .mart_history import history_tables
from .mart_manifest import MART_MANIFEST, MART_SCHEMA, verify_mart
from .mart_ruonia import RUONIA_TABLE, ruonia_table
from .mart_sources import FileDigests, source_fingerprint
from .refresh_progress import Progress, phase

HISTORY_DIRS = ("spread-history-cache", "carry-history-cache", "carry-screen-history-cache")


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
        if any(entry["status"] not in {"complete", "usable"} for entry in required):
            raise ValueError("incomplete pair coverage")
        secids = sorted({str(entry[leg]) for entry in required for leg in ("near", "far")})
        if manifest.get("contracts_sha256") != sha256_bytes(canonical_bytes(terms)):
            raise ValueError("contract input digest differs from manifest")
        required_terms = {
            secid: validate_contract_terms(secid, terms.get(secid)) for secid in secids
        }
        result = _all_valid_terms(terms, required_terms)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise DataLakeError(f"invalid required contract terms: {exc}") from exc
    return result, hashes


def _all_valid_terms(
    terms: dict[str, dict[str, Any]], required: dict[str, dict[str, Any]]
) -> list[dict[str, Any]]:
    result = dict(required)
    for secid, record in terms.items():
        if secid in result:
            continue
        try:
            result[secid] = validate_contract_terms(secid, record)
        except ValueError:
            continue
    return [result[secid] for secid in sorted(result)]


# Reader precedence (`resolve_candle_source`, `resolve_h1_source`, `MartReader.resolve_h1`).
CANDLE_FOLDERS = ("candles-screen", "candles", "candles/1h")


def _candle_paths(root: Path) -> list[Path]:
    """One file per `{secid}_{timeframe}` series: the copy every reader would select.

    A series mirrored in several folders is ingested once (#462); shadowed copies
    are unreachable through the readers and only inflated the mart.
    """
    chosen: dict[str, Path] = {}
    for folder in CANDLE_FOLDERS:
        directory = root / "data/w1" / folder
        for tf in ("1d", "1h"):
            for path in directory.glob(f"*_{tf}.json"):
                chosen.setdefault(path.name, path)
    return sorted(chosen.values())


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


def _field_paths(value: dict[str, Any], prefix: tuple[str, ...] = ()) -> list[list[str]]:
    paths: list[list[str]] = []
    for key, item in value.items():
        path = (*prefix, key)
        paths.append(list(path))
        if isinstance(item, dict):
            paths.extend(_field_paths(cast("dict[str, Any]", item), path))
    return paths


def _table(rows: list[dict[str, Any]]) -> pa.Table:
    if not rows:
        return cast(
            "pa.Table",
            cast(Any, pa.Table).from_pylist(
                [],
                schema=pa.schema(
                    [
                        pa.field("secid", pa.string()),
                        pa.field("present_fields", pa.list_(pa.list_(pa.string()))),
                    ]
                ),
            ),
        )
    fields = sorted({key for row in rows for key in row})
    columns = {key: [row.get(key) for row in rows] for key in fields}
    columns["present_fields"] = [_field_paths(row) for row in rows]
    try:
        return cast("pa.Table", cast(Any, pa.Table).from_pydict(columns))
    except (pa.ArrowException, ValueError, TypeError, OverflowError) as exc:
        raise DataLakeError(f"cannot encode contract terms: {exc}") from exc


def _write_tables(destination: Path, tables: dict[str, pa.Table]) -> dict[str, str]:
    result: dict[str, str] = {}
    for filename, table in tables.items():
        path = destination / filename
        cast(Any, pq.write_table)(table, path, compression="zstd", version="2.6")
        result[filename] = sha256_file(path)
    return result


def build_mart(
    root: Path,
    destination: Path,
    *,
    shared_root: Path | None = None,
    progress: Progress | None = None,
    publication_plan_sha256: str | None = None,
    digests: FileDigests | None = None,
) -> dict[str, Any]:
    """Build a new candidate only; the caller controls atomic activation.

    A refresh plan digest is bound into the body before hashing, so the bytes
    `verify_mart` checks are exactly the bytes that get published.
    """
    shared = root if shared_root is None else shared_root
    digests = digests or FileDigests()
    fingerprint = source_fingerprint(root, shared, digests)
    manifest = _load_manifest(root)
    contracts, contract_hashes = _contracts(root, manifest)
    validate_required_history(root)
    views = read_views(root)
    for view in views:
        validate_view(root, view)
    with phase(
        progress,
        "mart_candles",
        REFRESH_PCT_MART_CANDLES,
        "Преобразование свечей в расчётный формат…",
    ):
        series, candles = candle_table(root, _candle_paths(root))
    _verify_pair_sources(root, manifest, series)
    parts: list[tuple[pa.Table, pa.Table]] = []
    for name in HISTORY_DIRS:
        generated = root / HISTORY_GENERATION
        base, prefix = (generated, "data/") if (generated / name).is_dir() else (shared, "")
        directory = generated / name if prefix else shared / "data" / name
        if not directory.is_dir():
            raise DataLakeError("missing history cache directory")
        with phase(
            progress,
            "mart_" + name,
            REFRESH_PCT_MART_HISTORY,
            f"Преобразование истории: {len(parts) + 1} из {len(HISTORY_DIRS)}…",
        ):
            parts.append(history_tables(base, [directory], page_prefix=prefix))
    pages = pa.concat_tables([part[0] for part in parts])
    history = pa.concat_tables([part[1] for part in parts])
    benchmark_hash, benchmark = benchmark_table(shared / "data/benchmark/lqdt-lineage.json")
    ruonia_hash, ruonia = ruonia_table(shared / "data/benchmark-cache/CBR_RUONIA.json")
    destination.mkdir(parents=True, exist_ok=False)
    tables = {
        "candles.parquet": candles,
        "history-pages.parquet": pages,
        "history.parquet": history,
        "contracts.parquet": _table(contracts),
        "benchmark.parquet": benchmark,
        RUONIA_TABLE: ruonia,
    }
    body = {
        "source_fingerprint": fingerprint,
        "schema_version": MART_SCHEMA,
        "inputs_manifest_sha256": manifest["manifest_sha256"],
        "contract_input_sha256": contract_hashes,
        "history_requirements_sha256": history_requirements_digest(root),
        "history_views": views,
        "benchmark_input_sha256": benchmark_hash,
        "ruonia_input_sha256": ruonia_hash,
        "candle_series": series,
        "tables": _write_tables(destination, tables),
    }
    if publication_plan_sha256 is not None:
        body["publication_plan_sha256"] = publication_plan_sha256
    if fingerprint != source_fingerprint(root, shared, digests):
        raise DataLakeError("mart sources changed during build")
    result = {**body, "mart_sha256": sha256_bytes(canonical_bytes(body))}
    atomic_write_json(destination / MART_MANIFEST, result)
    with phase(
        progress,
        "verify_candidate",
        REFRESH_PCT_VERIFY_MART,
        "Контрольные суммы нового расчётного хранилища…",
    ):
        verify_mart(destination)
    return result
