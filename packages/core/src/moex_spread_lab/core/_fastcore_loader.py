"""Lazy loader and atomic clang builder for the optional C99 `_fastcore` extension."""

from __future__ import annotations

import ctypes
import hashlib
import importlib.util
import math
import os
import shutil
import subprocess
import sys
import sysconfig
import threading
import warnings
from contextlib import suppress
from pathlib import Path
from typing import Any, NamedTuple, cast

from moex_spread_lab.core.constants import (
    FASTCORE_STDERR_TAIL_CHARS,
)

_LOCK = threading.Lock()
_CACHE: dict[bool, Any] = {}


def _has_asan_runtime() -> bool:
    """Return True if the AddressSanitizer runtime is already loaded in this process."""
    try:
        proc = ctypes.CDLL(None)
        return hasattr(proc, "__asan_init")
    # CDLL/symbol probes fail with platform OSError/AttributeError on foreign builds.
    except (OSError, AttributeError):
        return False


# Release math flags (#506 Wave 5). `-fno-math-errno` lets gcc inline sqrt/sqrtss
# (no errno store) — measured bit-identical to the plain `-O3` build on every
# kernel workload. `-ffast-math`/`-ffinite-math-only`/`-fassociative-math` are
# rejected by contract: they change result bits against the Python mirror and
# fast-math sets FTZ/DAZ process-wide. Never add them here.
RELEASE_MATH_FLAGS = ["-O3", "-fno-math-errno"]
SANITIZE_MATH_FLAGS = ["-O1", "-g"]
SANITIZE_EXTRA_FLAGS = [
    "-DMOEX_FASTCORE_SANITIZE=1",
    "-fno-omit-frame-pointer",
    "-fsanitize=address,undefined",
    "-fno-sanitize-recover=all",
]


def _build_compile_command(
    cc: str,
    inc: str,
    c_path: Path,
    tmp_so: Path,
    *,
    sanitize: bool,
) -> list[str]:
    is_darwin = os.uname().sysname == "Darwin"
    cmd = [cc, "-std=c99"]
    if sanitize:
        cmd.extend(SANITIZE_EXTRA_FLAGS)
        if not is_darwin:
            cmd.append("-shared-libasan")
    cmd.extend(SANITIZE_MATH_FLAGS if sanitize else RELEASE_MATH_FLAGS)
    cmd.extend(
        [
            "-ffp-contract=off",
            "-shared",
            "-fPIC",
            f"-I{inc}",
            "-Wall",
            "-Wextra",
            "-Wno-unused-function",
            str(c_path),
            "-o",
            str(tmp_so),
            "-lm",
        ]
    )
    if is_darwin:
        cmd.extend(["-undefined", "dynamic_lookup"])
    return cmd


def _compiler_env() -> dict[str, str]:
    excluded = {
        "LD_PRELOAD",
        "DYLD_INSERT_LIBRARIES",
        "ASAN_OPTIONS",
        "LSAN_OPTIONS",
        "UBSAN_OPTIONS",
    }
    return {key: value for key, value in os.environ.items() if key not in excluded}


_COMPILER_FINGERPRINT_ENV = (
    "CPATH",
    "C_INCLUDE_PATH",
    "LIBRARY_PATH",
    "COMPILER_PATH",
    "GCC_EXEC_PREFIX",
    "CCC_OVERRIDE_OPTIONS",
    "SDKROOT",
    "DEVELOPER_DIR",
    "MACOSX_DEPLOYMENT_TARGET",
    "MACOSX_SDK_VERSION",
)


def _compiler_identity(cc: str) -> bytes:
    """Return the compiler driver's version/target identity for cache invalidation."""
    try:
        result = subprocess.run(
            [cc, "--version"],
            env=_compiler_env(),
            check=False,
            capture_output=True,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"{type(exc).__name__}:{exc}".encode("utf-8", errors="replace")
    return (
        str(result.returncode).encode("ascii") + b"\x00" + result.stdout + b"\x00" + result.stderr
    )


def _read_stamp(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


def _write_stamp(path: Path, value: str) -> None:
    # Best-effort freshness marker; a failed write only costs one rebuild.
    with suppress(OSError):
        path.write_text(value + "\n", encoding="utf-8")


def _build_fingerprint(c_bytes: bytes, *, sanitize: bool, cc: str, inc: str | None = None) -> str:
    """Hash source, interpreter, compiler and the effective compile arguments."""
    include = inc if inc is not None else (sysconfig.get_path("include") or "")
    args = _build_compile_command(
        cc, include, Path("_fastcore.c"), Path("_fastcore.so"), sanitize=sanitize
    )[1:]
    args.remove("_fastcore.c")
    output = args.index("-o")
    del args[output : output + 2]
    digest = hashlib.sha256()
    digest.update(c_bytes)
    digest.update(b"\x00")
    digest.update(b"sanitize" if sanitize else b"release")
    digest.update(b"\x00")
    digest.update(sys.version.encode("utf-8"))
    digest.update(b"\x00")
    digest.update(cc.encode("utf-8"))
    digest.update(b"\x00")
    digest.update(_compiler_identity(cc))
    digest.update(b"\x00")
    digest.update(sys.platform.encode("utf-8"))
    digest.update(b"\x00")
    digest.update(sysconfig.get_platform().encode("utf-8"))
    digest.update(b"\x00")
    for name in _COMPILER_FINGERPRINT_ENV:
        digest.update(name.encode("ascii"))
        digest.update(b"=")
        value = os.environ.get(name)
        digest.update(b"<unset>" if value is None else os.fsencode(value))
        digest.update(b"\x00")
    digest.update(b"\x00".join(arg.encode("utf-8") for arg in args))
    return digest.hexdigest()


def _drop_stale_binary(so_path: Path, stamp_path: Path) -> None:
    """A kernel that does not match the source must not be loaded."""
    so_path.unlink(missing_ok=True)
    stamp_path.unlink(missing_ok=True)


def _ensure_compiled(pkg_dir: Path, ext: str, *, sanitize: bool) -> Path:
    stem = "_fastcore_asan" if sanitize else "_fastcore"
    c_path = pkg_dir / "_fastcore.c"
    so_path = pkg_dir / f"{stem}{ext}"
    stamp_path = so_path.with_name(so_path.name + ".stamp")
    fail_path = so_path.with_name(so_path.name + ".failed")
    if not c_path.is_file():
        return so_path
    try:
        c_bytes = c_path.read_bytes()
    except OSError:
        return so_path
    cc = shutil.which("clang") or (None if sanitize else shutil.which("cc"))
    cc = cc or ""
    inc = sysconfig.get_path("include")
    if not (cc and inc and Path(inc, "Python.h").is_file()):
        if sanitize:
            raise RuntimeError(
                "MOEX_FASTCORE_SANITIZE=1 requires clang and Python development headers"
            )
        return so_path
    desired = _build_fingerprint(c_bytes, sanitize=sanitize, cc=cc, inc=inc)
    if so_path.is_file() and _read_stamp(stamp_path) == desired:
        return so_path
    if _read_stamp(fail_path) == desired:
        # Known-bad source for this toolchain: do not rebuild on every worker start.
        _drop_stale_binary(so_path, stamp_path)
        return so_path
    return _build_and_install(
        _BuildRequest(pkg_dir, c_path, so_path, cc, inc, ext, sanitize, desired, stem)
    )


class _BuildRequest(NamedTuple):
    pkg_dir: Path
    c_path: Path
    so_path: Path
    cc: str
    inc: str
    ext: str
    sanitize: bool
    desired: str
    stem: str


def _build_and_install(request: _BuildRequest) -> Path:
    so_path = request.so_path
    stamp_path = so_path.with_name(so_path.name + ".stamp")
    fail_path = so_path.with_name(so_path.name + ".failed")
    tmp_so = request.pkg_dir / f"{request.stem}.tmp.{os.getpid()}{request.ext}"
    cmd = _build_compile_command(
        request.cc, request.inc, request.c_path, tmp_so, sanitize=request.sanitize
    )
    try:
        res = subprocess.run(cmd, env=_compiler_env(), check=False, capture_output=True, text=True)
        if res.returncode != 0:
            stderr_tail = (res.stderr or "").strip()[-FASTCORE_STDERR_TAIL_CHARS:]
            _drop_stale_binary(so_path, stamp_path)
            _write_stamp(fail_path, request.desired)
            if request.sanitize:
                raise RuntimeError(
                    f"Sanitized _fastcore build failed ({res.returncode}): {stderr_tail}"
                )
            warnings.warn(
                f"_fastcore rebuild failed; falling back to pure Python. Compiler stderr: {stderr_tail}",
                RuntimeWarning,
                stacklevel=2,
            )
            return so_path
        os.replace(tmp_so, so_path)
        _write_stamp(stamp_path, request.desired)
        fail_path.unlink(missing_ok=True)
    finally:
        tmp_so.unlink(missing_ok=True)
        shutil.rmtree(f"{tmp_so}.dSYM", ignore_errors=True)
    return so_path


def _import_shared_module(so_path: Path) -> Any:
    spec = importlib.util.spec_from_file_location("moex_spread_lab.core._fastcore", so_path)
    if spec and spec.loader:
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    return None


def _load_sanitized_fastcore(pkg_dir: Path, ext: str) -> Any:
    if not _has_asan_runtime():
        raise RuntimeError(
            "MOEX_FASTCORE_SANITIZE=1 requires preloading the clang AddressSanitizer runtime "
            "(run via `uv run python scripts/run_sanitized_pytest.py ...`)."
        )
    so_path = _ensure_compiled(pkg_dir, ext, sanitize=True)
    mod = _import_shared_module(so_path)
    if mod is None:
        raise RuntimeError(f"Failed to load sanitized _fastcore from {so_path}")
    return mod


def load_fastcore() -> Any:
    """Return compiled `_fastcore` C module if available, else None (pure-Python fallback)."""
    if os.environ.get("MOEX_PROOF_DISABLE_C") == "1":
        return None
    sanitize = os.environ.get("MOEX_FASTCORE_SANITIZE") == "1"
    if sanitize in _CACHE:
        return _CACHE[sanitize]
    with _LOCK:
        if sanitize in _CACHE:
            return _CACHE[sanitize]
        pkg_dir = Path(__file__).resolve().parent
        ext = sysconfig.get_config_var("EXT_SUFFIX") or ".so"
        if sanitize:
            _CACHE[True] = _load_sanitized_fastcore(pkg_dir, ext)
            return _CACHE[True]
        # Any failure of the optional C extension falls back to pure Python, and the
        # negative result is cached so a broken build is not retried per call.
        loaded: Any = None
        try:
            so_path = _ensure_compiled(pkg_dir, ext, sanitize=False)
            loaded = _import_shared_module(so_path) if so_path.is_file() else None
        except (
            OSError,
            RuntimeError,
            ImportError,
            ValueError,
            AttributeError,
            TypeError,
            SystemError,
        ) as exc:
            warnings.warn(
                f"_fastcore unavailable ({exc}); falling back to pure Python.",
                RuntimeWarning,
                stacklevel=2,
            )
        _CACHE[False] = loaded
        return _CACHE[False]


def clean_obj(value: Any) -> Any:
    """Recursively replace non-finite floats with None via C99 ``fc.clean_obj`` when
    built, else the equivalent pure-Python ``math.isfinite`` fallback."""
    fc = load_fastcore()
    if fc is not None:
        return fc.clean_obj(value)
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, dict):
        return {key: clean_obj(item) for key, item in cast(dict[Any, Any], value).items()}
    if isinstance(value, (list, tuple)):
        return [clean_obj(item) for item in cast(list[Any] | tuple[Any, ...], value)]
    return value
