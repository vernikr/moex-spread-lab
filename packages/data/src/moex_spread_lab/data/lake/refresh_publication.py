"""Publish a complete candle directory and its manifest in one filesystem operation."""

from __future__ import annotations

import ctypes
import fcntl
import os
import shutil
import sys
import tempfile
from collections.abc import Callable, Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .bar_types import DataLakeError
from .contract_refresh import validate_required_terms
from .inputs_manifest import build_inputs_manifest, read_inputs_manifest
from .io import atomic_write_json

GENERATION_MANIFEST = "data/w1/inputs-manifest.json"


@contextmanager
def dataset_lock(root: Path, *, exclusive: bool = False) -> Generator[None]:
    descriptor = os.open(root, os.O_RDONLY)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
        yield
    finally:
        fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)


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


def _copy_inputs(root: Path, candidate: Path) -> None:
    source = root / "data/w1"
    target = candidate / "data/w1"
    if source.exists():
        shutil.copytree(source, target)
    else:
        target.mkdir(parents=True)


def _build_generation(
    root: Path, candidate: Path, files: dict[str, bytes], manifest_options: dict[str, Any]
) -> dict[str, Any]:
    _copy_inputs(root, candidate)
    for rel, raw in files.items():
        target = candidate / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)
    options = dict(manifest_options)
    require_contracts = options.pop("require_contracts", False)
    options.pop("contract_segments", None)
    manifest = build_inputs_manifest(candidate, **options)
    required = [
        entry
        for tf_map in manifest["pairs"].values()
        for entry in tf_map.values()
        if entry["status"] != "not_applicable"
    ]
    if any(entry["status"] != "complete" for entry in required):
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
    if target.exists():
        exchange_directories(candidate / "data/w1", target)
    else:
        os.replace(candidate / "data/w1", target)


def publish_inputs(
    root: Path,
    files: dict[str, bytes],
    manifest_options: dict[str, Any],
    check_cancelled: Callable[[], None] | None = None,
) -> tuple[bool, bool, str, str | None]:
    with dataset_lock(root, exclusive=True):
        if check_cancelled:
            check_cancelled()
        current = read_inputs_manifest(root)
        digest = current.get("manifest_sha256") if current else None
        changed = _content_changed(root, files)
        if not changed and current:
            if manifest_options.get("require_contracts"):
                validate_required_terms(root, manifest_options["contract_segments"])
            return False, True, "Проверено. Новых данных нет", digest
        with tempfile.TemporaryDirectory(
            prefix="refresh-generation-", dir=root / "data", ignore_cleanup_errors=True
        ) as tmp:
            candidate = Path(tmp)
            manifest = _build_generation(root, candidate, files, manifest_options)
            if check_cancelled:
                check_cancelled()
            _activate(candidate, root)
            return True, False, "Данные обновлены", manifest["manifest_sha256"]
