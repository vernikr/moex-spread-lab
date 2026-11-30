"""Process-startup SHA-256 digest over calculation packages only.

Covers ``packages/{core,data,accounting,strategies,proof}/src`` Python and C sources
(``.py``, ``.c``, ``.h``) while strictly excluding ``web``, ``remote``,
``tests``, ``*.egg-info``, compiled shared libraries, static assets, and runtime
data directories.
"""

from __future__ import annotations

import os
import threading
from pathlib import Path

from .derived_cache import canonical_bytes, sha256_bytes, sha256_file

MATH_CODE_DIGEST_SCHEMA = "msl.math-code-digest.v2"
CALCULATION_PACKAGES = ("core", "data", "accounting", "strategies", "proof")
_SOURCE_SUFFIXES = frozenset({".py", ".c", ".h"})
_INSTALLED_REPO_ROOT = Path(__file__).resolve().parents[5]

_PROCESS_DIGESTS: dict[Path, str] = {}
_DIGEST_LOCK = threading.Lock()


def _resolve_code_root(root: Path | None) -> Path:
    if root is not None:
        resolved = Path(root).resolve()
        packages_dir = resolved / "packages"
        if packages_dir.is_dir() and any(
            (packages_dir / pkg / "src").is_dir() for pkg in CALCULATION_PACKAGES
        ):
            return resolved
    return _INSTALLED_REPO_ROOT


def _excluded_dirname(name: str) -> bool:
    return name.startswith((".", "__pycache__")) or name.endswith(".egg-info") or name == "build"


def _is_calculation_source(path: Path) -> bool:
    return not path.name.startswith(".") and path.suffix in _SOURCE_SUFFIXES and path.is_file()


def _walk_package_sources(code_root: Path, src_dir: Path) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for current, dirnames, filenames in os.walk(src_dir):
        dirnames[:] = sorted(d for d in dirnames if not _excluded_dirname(d))
        current_path = Path(current)
        for name in sorted(filenames):
            file_path = current_path / name
            if _is_calculation_source(file_path):
                found.append((file_path.relative_to(code_root).as_posix(), sha256_file(file_path)))
    return found


def _calculation_source_hashes(code_root: Path) -> list[tuple[str, str]]:
    entries: list[tuple[str, str]] = []
    for pkg in CALCULATION_PACKAGES:
        src_dir = code_root / "packages" / pkg / "src"
        if src_dir.is_dir():
            entries.extend(_walk_package_sources(code_root, src_dir))
    entries.sort(key=lambda item: item[0])
    return entries


def _compute_digest(code_root: Path) -> str:
    payload = {
        "schema": MATH_CODE_DIGEST_SCHEMA,
        "files": _calculation_source_hashes(code_root),
    }
    return sha256_bytes(canonical_bytes(payload))


def math_code_digest(root: Path | None = None, *, fresh: bool = False) -> str:
    """Return deterministic calculation-code SHA-256, memoized once per process."""
    code_root = _resolve_code_root(root)
    if fresh:
        return _compute_digest(code_root)
    with _DIGEST_LOCK:
        cached = _PROCESS_DIGESTS.get(code_root)
        if cached is not None:
            return cached
        digest = _compute_digest(code_root)
        _PROCESS_DIGESTS[code_root] = digest
        return digest


def clear_math_code_digest_cache() -> None:
    """Reset the process memoization map (for isolation in unit tests)."""
    with _DIGEST_LOCK:
        _PROCESS_DIGESTS.clear()
