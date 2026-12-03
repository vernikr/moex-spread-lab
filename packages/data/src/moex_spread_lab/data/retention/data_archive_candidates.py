"""Explicit, verified archival of non-runtime research candidates.

Maintenance-window tool: the advisory lock excludes this CLI, not arbitrary writers;
active data, compact artifacts and control files are excluded.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import tarfile
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TypedDict, cast

from compression import zstd

from moex_spread_lab.core.constants import (
    READ_CHUNK_BYTES,
    ZSTD_LEVEL,
)
from moex_spread_lab.core.w0 import JsonObject, as_str_dict, canonical_bytes, sha256_file
from moex_spread_lab.data.lake.bar_types import DataLakeError
from moex_spread_lab.data.lake.io import writer_lock
from moex_spread_lab.data.lake.parquet_catalog import parse_lake_manifest

from . import data_retention as _data_retention
from .data_inventory import _inspect_file, _policy, build_data_inventory
from .data_retention import (
    DataRetentionError,
    _prune_empty_parents,
    _safe_data_path,
    _validate_archive_path,
)

SCHEMA = "data-archive-candidates.v1"
GROUPS = {
    "analytics/derived",
    "w1/candles-common",
    "w1/candles/10m",
    "w1/candles/unknown",
    "w1/perpetual-history-discovery",
}


class _CandidateEntry(TypedDict):
    """One verified candidate file as stored in a plan, receipt or manifest."""

    path: str
    logical_bytes: int
    sha256: str


def read_payload_object(path: Path, label: str) -> JsonObject:
    """Read a plan or receipt as a JSON object; a missing file still raises ``OSError``."""
    try:
        decoded: object = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise _data_retention.DataRetentionError(f"cannot read {label}: {path}: {exc}") from exc
    return as_str_dict(decoded, label=label, error=_data_retention.DataRetentionError)


def _eligible(path: str, metadata: dict[str, Any]) -> bool:
    policy = _policy(path, metadata)
    if policy.dataset not in GROUPS or policy.classification not in {
        "archive_candidate",
        "derived_archive_candidate",
    }:
        return False
    if path.startswith("analytics/"):
        # Never collect compact artifacts, inventory, plans, journals or settings.
        return (
            len(Path(path).parts) == 2
            and path.endswith(".json")
            and not Path(path).name.startswith(("data-", "archive-"))
            and metadata.get("schema_version") is not None
        )
    return True


def _entries(payload: JsonObject) -> list[_CandidateEntry]:
    return cast(list[_CandidateEntry], payload.get("files", []))


def _fingerprint(files: list[_CandidateEntry]) -> str:
    return hashlib.sha256(canonical_bytes(files)).hexdigest()


def _json_new(path: Path, value: JsonObject) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as handle:
        handle.write(json.dumps(value, indent=2, sort_keys=True) + "\n")
        handle.flush()
        os.fsync(handle.fileno())


def _registered_sources(root: Path) -> set[Path]:
    manifest = root / "data-lake" / "manifest.json"
    if not manifest.exists() and not manifest.is_symlink():
        return set()
    try:
        records = parse_lake_manifest(manifest)["datasets"]
    except DataLakeError as exc:
        raise DataRetentionError(f"cannot safely inspect lake manifest: {exc}") from exc
    registered: set[Path] = set()
    for record in cast(list[object], records):
        if not isinstance(record, dict):
            raise DataRetentionError("invalid legacy path in lake manifest")
        value = cast(dict[str, Any], record).get("legacy_path")
        if not isinstance(value, str) or not value:
            raise DataRetentionError("invalid legacy path in lake manifest")
        path = Path(value)
        registered.add((path if path.is_absolute() else root / path).resolve())
    return registered


def build_plan(root: Path, archive: Path) -> dict[str, Any]:
    root = root.resolve()
    archive = _validate_archive_path(root, archive)
    if archive.exists() or archive.is_symlink():
        raise DataRetentionError("archive destination already exists")
    registered = _registered_sources(root)
    inventory = build_data_inventory(root, include_hashes=True)
    entries = cast(list[JsonObject], inventory["files"])
    files: list[dict[str, Any]] = sorted(
        (
            {
                "path": str(entry["path"]),
                "logical_bytes": cast(int, entry["logical_bytes"]),
                "sha256": str(entry["sha256"]),
            }
            for entry in entries
            if _eligible(str(entry["path"]), cast(dict[str, Any], entry.get("metadata", {})))
            and (root / "data" / str(entry["path"])).resolve() not in registered
        ),
        key=lambda entry: entry["path"],
    )
    return {
        "schema_version": SCHEMA,
        "root": str(root),
        "archive": str(archive),
        "files": files,
        "source_fingerprint": _fingerprint(cast(list[_CandidateEntry], files)),
        "file_count": len(files),
        "logical_bytes": sum(e["logical_bytes"] for e in cast(list[_CandidateEntry], files)),
    }


def _validate_entry(entry: JsonObject, root: Path, seen: set[str]) -> None:
    relative = entry.get("path")
    if (
        not isinstance(relative, str)
        or not relative
        or relative == "."
        or Path(relative).as_posix() != relative
        or relative in seen
    ):
        raise DataRetentionError("invalid or duplicate candidate path")
    source = _safe_data_path(root, relative)
    if (
        not source.is_file()
        or not _eligible(relative, _inspect_file(source))
        or source.stat().st_size != entry.get("logical_bytes")
        or sha256_file(source) != entry.get("sha256")
    ):
        raise DataRetentionError(f"stale or ineligible candidate: {relative}")
    seen.add(relative)


def _validate(plan: JsonObject, root: Path) -> None:
    if plan.get("schema_version") != SCHEMA or plan.get("root") != str(root.resolve()):
        raise DataRetentionError(
            "unsupported plan or different repository root; regenerate dry-run"
        )
    files = plan.get("files")
    if not isinstance(files, list) or not files:
        raise DataRetentionError("plan must contain candidates")
    seen: set[str] = set()
    registered = _registered_sources(root)
    for entry in cast(list[JsonObject], files):
        _validate_entry(entry, root, seen)
        source = _safe_data_path(root, cast(str, entry["path"]))
        if source.resolve() in registered:
            raise DataRetentionError(f"candidate is a registered lake source: {entry['path']}")
    entries = _entries(plan)
    if entries != sorted(entries, key=lambda e: e["path"]) or _fingerprint(entries) != plan.get(
        "source_fingerprint"
    ):
        raise DataRetentionError("source fingerprint mismatch")
    _validate_archive_path(root, Path(cast(str, plan["archive"])))


def verify_archive(path: Path, manifest: JsonObject) -> None:
    # The drain loop below reads the stream to EOF, which is exactly where
    # compression.zstd verifies the frame checksum (ZstdFile, read path).
    with zstd.ZstdFile(path, mode="rb") as stream:
        with tarfile.open(fileobj=stream, mode="r|") as tar:
            _data_retention.verify_tar(
                tar, _entries(manifest), "manifest.json", canonical_bytes(manifest)
            )
        while stream.read(READ_CHUNK_BYTES):
            pass


def _publish(
    root: Path,
    plan: JsonObject,
    archive: Path,
) -> JsonObject:
    if archive.exists() or archive.is_symlink():
        raise DataRetentionError("archive destination already exists")
    manifest: JsonObject = {
        **plan,
        "created_at": datetime.now(UTC).isoformat(),
    }
    archive.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=f".{archive.name}.", dir=archive.parent)
    staging = Path(name)
    try:
        with os.fdopen(fd, "wb") as raw:
            # ZstdFile does not close the wrapped file object (the old
            # closefd=False contract), so `raw` stays ours to flush/fsync.
            with (
                zstd.ZstdFile(
                    raw,
                    mode="wb",
                    options={
                        zstd.CompressionParameter.compression_level: ZSTD_LEVEL,
                        zstd.CompressionParameter.checksum_flag: True,
                    },
                ) as stream,
                tarfile.open(fileobj=stream, mode="w|") as tar,
            ):
                _data_retention.write_tar(
                    tar, root, _entries(manifest), "manifest.json", canonical_bytes(manifest)
                )
            raw.flush()
            os.fsync(raw.fileno())
        verify_archive(staging, manifest)
        _validate(plan, root)
        # Atomic, no-clobber publication on the same filesystem.
        os.link(staging, archive)
    finally:
        staging.unlink(missing_ok=True)
    return manifest


def _archive_only_candidates(
    root: Path, plan: JsonObject, archive: Path, receipt: Path
) -> JsonObject:
    if receipt.exists() or receipt.is_symlink():
        raise DataRetentionError("verification receipt already exists")
    manifest = _publish(root, plan, archive)
    result: JsonObject = {
        "status": "verified",
        "archive_sha256": sha256_file(archive),
        "manifest": manifest,
    }
    _json_new(receipt, result)
    return result


def _delete_verified_sources(root: Path, files: list[_CandidateEntry], deleted: list[str]) -> None:
    for entry in files:
        source = _safe_data_path(root, entry["path"])
        if sha256_file(source) != entry["sha256"]:
            raise DataRetentionError("source changed during apply; stop concurrent writers")
        source.unlink()
        deleted.append(entry["path"])
    _prune_empty_parents(root, files)


def _apply_candidates(
    root: Path, plan: JsonObject, archive: Path, receipt: Path, report: Path
) -> JsonObject:
    record = read_payload_object(receipt, "verification receipt")
    manifest = cast(JsonObject, record["manifest"])
    if (
        record.get("status") != "verified"
        or any(manifest.get(k) != v for k, v in plan.items())
        or sha256_file(archive) != record["archive_sha256"]
    ):
        raise DataRetentionError("verified archive does not match plan")
    verify_archive(archive, manifest)
    _validate(plan, root)
    deleted: list[str] = []
    result: JsonObject = {
        "status": "prepared",
        "archive": str(archive),
        "archive_sha256": record["archive_sha256"],
        "source_fingerprint": plan["source_fingerprint"],
        "deleted": [],
    }
    _json_new(report, result)
    try:
        _delete_verified_sources(root, _entries(plan), deleted)
        result["status"] = "applied"
        result["deleted"] = list(deleted)
    except Exception:
        result["status"] = "interrupted"
        result["deleted"] = list(deleted)
        raise
    finally:
        temporary = report.with_name(report.name + ".tmp")
        _json_new(temporary, result)
        os.replace(temporary, report)
    return result


def execute(root: Path, plan_path: Path, mode: str, archive: Path | None = None) -> dict[str, Any]:
    """Create a deterministic plan, publish only, or explicitly remove verified sources."""
    resolved_root = root.resolve()
    plan_path = _validate_archive_path(resolved_root, plan_path)
    if (resolved_root / "data").is_symlink():
        raise DataRetentionError("symlink data root is not supported")
    with (resolved_root / ".data-archive-candidates.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise DataRetentionError("another candidate archive operation is running") from exc
        if mode == "dry-run":
            if archive is None:
                raise DataRetentionError("--archive is required for dry-run")
            plan = build_plan(resolved_root, archive)
            _json_new(plan_path, cast(JsonObject, dict(plan)))
            return cast(JsonObject, {"status": "planned", **plan})
        if mode not in {"archive-only", "apply"}:
            raise DataRetentionError("unknown archive mode")
        plan = read_payload_object(plan_path, "candidate plan")
        _validate(plan, resolved_root)
        archive_path = Path(cast(str, plan["archive"]))
        receipt = archive_path.with_name(archive_path.name + ".verified.json")
        report = archive_path.with_name(archive_path.name + ".apply.json")
        if plan_path in {archive_path, receipt, report}:
            raise DataRetentionError("plan and archive output paths must be distinct")
        if mode == "archive-only":
            return _archive_only_candidates(resolved_root, plan, archive_path, receipt)
        with writer_lock(resolved_root / "data-lake" / "locks" / "manifest.lock"):
            return _apply_candidates(resolved_root, plan, archive_path, receipt, report)
