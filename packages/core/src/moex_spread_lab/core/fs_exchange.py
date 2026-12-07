"""Directory exchange through the platform syscall, plus its capability policy.

Publication of a data generation lands by swapping two directories in one operation
(`renameat2(..., RENAME_EXCHANGE)` on Linux, `renamex_np(..., RENAME_SWAP)` on macOS).
This module owns that syscall and the shipped policy that says which refusals mean
"this filesystem cannot exchange" rather than "the caller passed something wrong".
The test-side fallback reads the same policy, so a runtime check and the tests cannot
disagree about what a host supports.
"""

from __future__ import annotations

import ctypes
import errno
import json
import os
import shutil
import sys
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import cast

from .constants import CORE_REPO_ROOT_LEVELS, FS_EXCHANGE_POLICY_PATH

# The exchange flag is 2 on both supported platforms: RENAME_EXCHANGE of renameat2(2)
# and RENAME_SWAP of renamex_np(2), one value for both. -100 is AT_FDCWD: both
# exchange paths resolve against the process working directory.
EXCHANGE_FLAG_EXCHANGE = 2  # magic-ok: syscall ABI constant from renameat2(2)/renamex_np(2)
AT_FDCWD = -100  # magic-ok: syscall ABI constant; "resolve path against the process cwd"


class FsExchangeContractError(RuntimeError):
    """The shipped exchange policy is missing or malformed."""


def load_policy() -> dict[str, object]:
    """Read and validate the shipped capability policy."""
    path = Path(__file__).resolve().parents[CORE_REPO_ROOT_LEVELS] / FS_EXCHANGE_POLICY_PATH
    try:
        policy: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise FsExchangeContractError(f"cannot read exchange policy: {exc}") from exc
    if not isinstance(policy, dict):
        raise FsExchangeContractError("unsupported or malformed exchange policy")
    document = cast("dict[str, object]", policy)
    if document.get("schema_version") != "msl.fs-exchange-contract/1":
        raise FsExchangeContractError("unsupported or malformed exchange policy")
    return document


def unsupported_errno(policy: dict[str, object] | None = None) -> frozenset[int]:
    """Errno values that mean "this filesystem cannot exchange", not "bad arguments"."""
    table: object = (policy or load_policy()).get("unsupported_errno")
    if not isinstance(table, dict) or not table:
        raise FsExchangeContractError("exchange policy has no unsupported-errno table")
    names = cast("Mapping[object, object]", table)
    return frozenset(getattr(errno, str(name)) for name in names)


def exchange_directories(left: Path, right: Path) -> None:
    """Swap two existing directories atomically; there is no rename-away fallback.

    Unsupported filesystems must fail closed: publication correctness depends on the
    switch being a single operation, not on a lock held against every reader.
    """
    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform == "darwin":
        result = libc.renamex_np(os.fsencode(left), os.fsencode(right), EXCHANGE_FLAG_EXCHANGE)
    elif sys.platform.startswith("linux"):
        result = libc.renameat2(
            AT_FDCWD,
            os.fsencode(left),
            AT_FDCWD,
            os.fsencode(right),
            EXCHANGE_FLAG_EXCHANGE,
        )
    else:
        raise OSError("atomic directory exchange is unsupported on this platform")
    if result != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))


def probe_errno(directory: Path | str = ".") -> int | None:
    """Swap two scratch directories under `directory`; return the refusal errno.

    `None` means the real exchange worked. The scratch tree is always removed.
    """
    scratch = Path(tempfile.mkdtemp(prefix=".exchange-probe-", dir=directory))
    failure: OSError | None = None
    try:
        left, right = scratch / "left", scratch / "right"
        left.mkdir()
        right.mkdir()
        exchange_directories(left, right)
    except OSError as error:
        failure = error
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    return None if failure is None else failure.errno
