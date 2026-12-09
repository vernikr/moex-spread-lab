"""Provisioning of the isolated benchmark candidate checkout.

``MOEX_BENCH_DATA`` selects how ``data/`` and ``data-lake/`` reach the candidate:
``clone`` (APFS copy-on-write, macOS default), ``copy`` (private byte copy, portable
default) or ``symlink`` (read-only by convention; trusted candidates only);
``clone`` falls back to ``copy``. The candidate is trusted code, not a sandbox:
``data/analytics`` is always a private copy;
``research-settings.json`` is never shared."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

_DATA_MODE_ENV = "MOEX_BENCH_DATA"
_DATA_NAMES = ("data", "data-lake")


def _has_symlinks(src: Path) -> bool:
    if src.is_symlink():
        return True
    return any(
        path.is_symlink()
        and not (
            src.name == "data"
            and path == src / "mart"
            and path.readlink() == Path("w1/mart")
            and path.is_dir()
        )
        for path in src.rglob("*")
    )


def _sources(root: Path) -> list[tuple[str, Path]]:
    """The data trees that exist in `root`; missing ones are simply skipped."""
    return [(name, src) for name in _DATA_NAMES if (src := root / name).exists()]


def _check_source(root: Path) -> None:
    for name, src in _sources(root):
        if _has_symlinks(src):
            raise RuntimeError(f"{name} contains symlinks; refusing to provision external targets")


def _private_analytics(root: Path, candidate: Path) -> None:
    analytics = candidate / "data" / "analytics"
    analytics.mkdir(parents=True, exist_ok=True)
    if (original := root / "data" / "analytics" / "research-settings.json").is_file():
        shutil.copy2(original, analytics / "research-settings.json")


def copy_data(root: Path, candidate: Path) -> None:
    _check_source(root)
    for name, src in _sources(root):
        ignored = shutil.ignore_patterns("analytics") if name == "data" else None
        shutil.copytree(src, candidate / name, ignore=ignored, symlinks=True)
    _private_analytics(root, candidate)


def clone_data(root: Path, candidate: Path) -> None:
    _check_source(root)
    for name, src in _sources(root):
        for child in sorted(src.iterdir()):
            if name == "data" and child.name == "analytics":
                continue
            dest = candidate / name / child.name
            dest.parent.mkdir(parents=True, exist_ok=True)
            result = subprocess.run(
                ["cp", "-cR", str(child), str(dest)],
                capture_output=True,
                text=True,
                check=False,
            )
            if result.returncode:
                raise RuntimeError(f"cp -cR failed for {name}/{child.name}: {result.stderr[:300]}")
    _private_analytics(root, candidate)


def link_data(root: Path, candidate: Path) -> None:
    _check_source(root)
    for name, src in _sources(root):
        dest = candidate / name
        dest.mkdir(parents=True, exist_ok=True)
        for child in sorted(src.iterdir()):
            if name == "data" and child.name == "analytics":
                _private_analytics(root, candidate)
                continue
            os.symlink(child, dest / child.name)


def provision_data(root: Path, candidate: Path, mode: str | None = None) -> str:
    mode = (mode or os.environ.get(_DATA_MODE_ENV, "auto")).strip().lower()
    if mode not in {"auto", "clone", "copy", "symlink"}:
        raise ValueError(f"{_DATA_MODE_ENV} must be one of auto|clone|copy|symlink")
    if mode == "auto":
        mode = "clone" if sys.platform == "darwin" else "copy"
    if mode == "clone":
        try:
            clone_data(root, candidate)
            return "clone"
        except (OSError, RuntimeError, subprocess.SubprocessError):
            # Partial clones must never leak into the candidate.
            for name, _src in _sources(root):
                shutil.rmtree(candidate / name, ignore_errors=True)
            copy_data(root, candidate)
            return "copy"
    if mode == "symlink":
        link_data(root, candidate)
        return "symlink"
    copy_data(root, candidate)
    return "copy"
