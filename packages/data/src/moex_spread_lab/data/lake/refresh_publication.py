"""Publish a complete candle directory and its manifest in one filesystem operation."""

from __future__ import annotations

import ctypes
import os
import shutil
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from moex_spread_lab.core.constants import (
    REFRESH_PCT_ACTIVATE,
    REFRESH_PCT_APPLYING,
    REFRESH_PCT_COMPARE,
    REFRESH_PCT_MART_CANDLES,
    REFRESH_PCT_PREPARE,
)
from moex_spread_lab.core.w0 import canonical_bytes, sha256_bytes

from .bar_types import DataLakeError
from .contract_refresh import validate_required_terms
from .history_refresh import HISTORY_GENERATION, validate_required_history
from .inputs_manifest import build_inputs_manifest, read_inputs_manifest
from .io import atomic_write_bytes, atomic_write_json, dataset_lock
from .mart_builder import build_mart
from .mart_manifest import MART_MANIFEST, verify_mart
from .mart_sources import FileDigests, source_fingerprint
from .refresh_progress import Progress, phase

GENERATION_MANIFEST = "data/w1/inputs-manifest.json"


def exchange_directories(left: Path, right: Path) -> None:
    """No rename-away/rename-back fallback: unsupported filesystems must fail closed."""
    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform == "darwin":
        result = libc.renamex_np(os.fsencode(left), os.fsencode(right), 2)
    elif sys.platform.startswith("linux"):
        result = libc.renameat2(-100, os.fsencode(left), -100, os.fsencode(right), 2)
    else:
        raise OSError("atomic directory exchange is unsupported on this platform")
    if result != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))


def _link_or_copy(source: str, target: str) -> None:
    """Hard-link an unchanged input into the candidate; copy across filesystems.

    Safe because nothing in this package rewrites a `data/w1` or history-cache file
    in place: every writer replaces the path atomically (new inode), so a later
    write never reaches the other link (#466).
    """
    try:
        os.link(source, target)
    except OSError:
        shutil.copy2(source, target)


def _copy_inputs(root: Path, candidate: Path) -> None:
    source = root / "data/w1"
    target = candidate / "data/w1"
    if source.exists():
        shutil.copytree(
            source, target, ignore=shutil.ignore_patterns("mart"), copy_function=_link_or_copy
        )
    else:
        target.mkdir(parents=True)
    # Promote retained funding evidence into the atomic generation once. Never mutate
    # the serving legacy cache while fetching or publish newly downloaded pages there.
    for folder in ("spread-history-cache", "carry-history-cache", "carry-screen-history-cache"):
        source_cache = root / "data" / folder
        generation_cache = candidate / HISTORY_GENERATION / folder
        if source_cache.is_dir() and not generation_cache.exists():
            shutil.copytree(source_cache, generation_cache, copy_function=_link_or_copy)


def _build_generation(
    root: Path, candidate: Path, files: dict[str, bytes], manifest_options: dict[str, Any]
) -> dict[str, Any]:
    _copy_inputs(root, candidate)
    for rel, raw in files.items():
        # Replace, never write in place: the old path may be a hard link to the live set.
        atomic_write_bytes(candidate / rel, raw)
    options = dict(manifest_options)
    require_contracts = options.pop("require_contracts", False)
    options.pop("contract_segments", None)
    history_queries = options.pop("history_queries", None)
    if history_queries is not None:
        validate_required_history(candidate, history_queries)
    manifest = build_inputs_manifest(candidate, **options)
    required = [
        entry
        for tf_map in manifest["pairs"].values()
        for entry in tf_map.values()
        if entry["status"] != "not_applicable"
    ]
    if any(
        entry["status"] != "usable"
        or entry.get("retrieval") != "verified"
        or (
            entry["timeframe"] == "1d"
            and entry.get("session_gaps") != "compared_source_inventories"
        )
        for entry in required
    ):
        raise DataLakeError("incomplete_pair_coverage")
    if require_contracts:
        validate_required_terms(
            candidate, [{"near": entry["near"], "far": entry["far"]} for entry in required]
        )
    atomic_write_json(candidate / GENERATION_MANIFEST, manifest)
    return manifest


def _content_changed(root: Path, files: dict[str, bytes]) -> bool:
    return any(
        not (root / rel).is_file() or (root / rel).read_bytes() != raw for rel, raw in files.items()
    )


def _activate(candidate: Path, root: Path) -> None:
    target = root / "data/w1"
    link = root / "data/mart"
    created = False
    if link.is_symlink():
        if os.readlink(link) != "w1/mart":
            raise DataLakeError("data/mart is not the generation link")
    elif link.exists():
        raise DataLakeError("data/mart must be a generation link")
    else:
        os.symlink("w1/mart", link)
        created = True
    try:
        if target.exists():
            exchange_directories(candidate / "data/w1", target)
        else:
            os.replace(candidate / "data/w1", target)
    except OSError:
        if created:
            link.unlink()
        raise


def _candidate_mart(
    root: Path,
    candidate: Path,
    progress: Progress | None = None,
    plan: str | None = None,
    digests: FileDigests | None = None,
) -> dict[str, Any]:
    return build_mart(
        candidate,
        candidate / "data/w1/mart",
        shared_root=root,
        progress=progress,
        publication_plan_sha256=plan,
        digests=digests,
    )


def _active_mart(root: Path) -> dict[str, Any] | None:
    path = root / "data/mart"
    if not path.is_symlink() and not path.exists():
        return None
    if not path.is_symlink() or os.readlink(path) != "w1/mart":
        raise DataLakeError("data/mart must be a generation link")
    if not (path / MART_MANIFEST).is_file():
        raise DataLakeError("active data mart is incomplete")
    return verify_mart(path)


def publish_mart(root: Path) -> dict[str, Any]:
    """Build and activate a mart using only local inputs under the generation lock."""
    with dataset_lock(root, exclusive=True):
        current = _active_mart(root)
        with tempfile.TemporaryDirectory(prefix="mart-generation-", dir=root / "data") as tmp:
            candidate = Path(tmp)
            _copy_inputs(root, candidate)
            mart = _candidate_mart(root, candidate)
            if current is None or current["mart_sha256"] != mart["mart_sha256"]:
                _activate(candidate, root)
            return mart


def _refresh_candidate(
    root: Path,
    candidate: Path,
    files: dict[str, bytes],
    options: dict[str, Any],
    current: dict[str, Any] | None,
    changed: bool,
) -> dict[str, Any]:
    if changed or current is None:
        return _build_generation(root, candidate, files, options)
    if options.get("require_contracts"):
        validate_required_terms(root, options["contract_segments"])
    if options.get("history_queries") is not None:
        validate_required_history(root, options["history_queries"])
    _copy_inputs(root, candidate)
    return current


def _plan_digest(options: dict[str, Any]) -> str:
    days = options.get("trading_days")
    return sha256_bytes(
        canonical_bytes({**options, "trading_days": sorted(days) if days is not None else None})
    )


def _can_reuse(
    root: Path,
    changed: bool,
    current: dict[str, Any] | None,
    mart: dict[str, Any] | None,
    plan: str,
    digests: FileDigests | None = None,
) -> bool:
    return (
        not changed
        and current is not None
        and mart is not None
        and mart.get("publication_plan_sha256") == plan
        and mart.get("source_fingerprint") == source_fingerprint(root, root, digests)
    )


def _plan_changed(mart: dict[str, Any] | None, plan: str) -> bool:
    return mart is None or mart.get("publication_plan_sha256") != plan


def _same_generation(
    changed: bool,
    current: dict[str, Any] | None,
    active: dict[str, Any] | None,
    candidate: dict[str, Any],
) -> bool:
    return (
        not changed
        and current is not None
        and active is not None
        and active["mart_sha256"] == candidate["mart_sha256"]
    )


def _cancel(callback: Callable[[], None] | None) -> None:
    if callback:
        callback()


def publish_inputs(
    root: Path,
    files: dict[str, bytes],
    manifest_options: dict[str, Any],
    check_cancelled: Callable[[], None] | None = None,
    progress: Progress | None = None,
    digests: FileDigests | None = None,
) -> tuple[bool, bool, str, str | None]:
    plan_digest = _plan_digest(manifest_options)
    digests = digests or FileDigests()
    with dataset_lock(root, exclusive=True):
        _cancel(check_cancelled)
        with phase(
            progress, "verify_active", REFRESH_PCT_APPLYING, "Проверка целостности рабочего набора…"
        ):
            current = read_inputs_manifest(root)
            digest = current.get("manifest_sha256") if current else None
            changed = _content_changed(root, files)
            active_mart = _active_mart(root)
        with phase(
            progress,
            "compare_sources",
            REFRESH_PCT_COMPARE,
            "Сравнение исходных файлов и плана обновления…",
        ):
            reusable = _can_reuse(root, changed, current, active_mart, plan_digest, digests)
        if reusable:
            _cancel(check_cancelled)
            return False, True, "Проверено. Новых данных нет", digest
        with tempfile.TemporaryDirectory(
            prefix="refresh-generation-", dir=root / "data", ignore_cleanup_errors=True
        ) as tmp:
            candidate = Path(tmp)
            with phase(
                progress,
                "prepare_generation",
                REFRESH_PCT_PREPARE,
                "Подготовка и проверка нового набора…",
            ):
                # Rebuild the manifest for a changed plan, even if file bytes match.
                manifest = _refresh_candidate(
                    root,
                    candidate,
                    files,
                    manifest_options,
                    current,
                    changed or _plan_changed(active_mart, plan_digest),
                )
            with phase(
                progress,
                "build_mart",
                REFRESH_PCT_MART_CANDLES,
                "Сборка и проверка расчётного хранилища…",
            ):
                mart = _candidate_mart(root, candidate, progress, plan_digest, digests)
            _cancel(check_cancelled)
            if _same_generation(changed, current, active_mart, mart):
                return False, True, "Проверено. Новых данных нет", digest
            with phase(
                progress,
                "activate_generation",
                REFRESH_PCT_ACTIVATE,
                "Атомарное переключение на проверенный набор…",
            ):
                _activate(candidate, root)
            return True, False, "Данные обновлены", manifest["manifest_sha256"]
