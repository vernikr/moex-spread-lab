"""Run package suites on filesystems that cannot exchange two directories atomically.

Publication swaps a whole data generation with `RENAME_EXCHANGE` / `RENAME_SWAP` by
design, and the product fails closed when the filesystem refuses (see
`moex_spread_lab.core.fs_exchange`). Sandbox filesystems — overlayfs, virtiofs /
gRPC-FUSE, 9p, gVisor, NFS — refuse it. That is a host limitation, not a product
defect: every test that reaches `publish_inputs`/`publish_mart` then fails for one
shared reason, which hides real regressions behind environment noise.

This plugin keeps the distinction visible instead of hiding it:

* the capability is probed once per session through `core.fs_exchange`, the same
  contract the product's refusal classification uses;
* on a capable filesystem (tmpfs/ext4/xfs/btrfs) nothing is patched and the suites
  exercise the shipped behaviour unchanged;
* on an incapable filesystem a three-rename fallback is installed for the session and
  the report header names the mode. It preserves the observable post-condition (the
  candidate becomes the live path, the old generation lands where the candidate was)
  but not crash atomicity — the live path is briefly absent;
* refusals outside the policy's unsupported-errno set (EPERM, EACCES) are raised:
  they signal a broken environment, not an unsupported operation.

A green run under the fallback is not evidence that publication works on that
filesystem at runtime; the product still refuses to publish there.
"""

from __future__ import annotations

import importlib
import os
import tempfile
import uuid
from pathlib import Path
from typing import Protocol, cast


class _ExchangeSeam(Protocol):
    """The publication module attribute the product and its tests patch."""

    exchange_directories: object


class _TestFallback(Protocol):
    """The three-rename stand-in; the marker lets repeated installs stay idempotent."""

    is_test_fallback: bool

    def __call__(self, left: Path, right: Path) -> None: ...


EXCHANGE_MODULE = "moex_spread_lab.data.lake.refresh_publication"


def _probe(directory: Path, probe=None) -> int | None:
    from moex_spread_lab.core.fs_exchange import probe_errno

    return (probe or probe_errno)(directory)


def _policy_errnos() -> frozenset[int]:
    from moex_spread_lab.core.fs_exchange import unsupported_errno

    return unsupported_errno()


def _rename_exchange_fallback(left: Path, right: Path) -> None:
    left, right = Path(left), Path(right)
    temporary = right.parent / f".{right.name}.exchange-{uuid.uuid4().hex}"
    os.rename(right, temporary)
    try:
        os.rename(left, right)
    except BaseException:
        os.rename(temporary, right)
        raise
    os.rename(temporary, left)


def install(directory: Path | str = ".", probe=None) -> bool:
    """Install the fallback iff the filesystem under `directory` refuses the exchange.

    `probe` exists for the shim's own tests; the default answers about the real
    filesystem so a simulation cannot talk the shim into covering for a defect.
    """
    module = cast("_ExchangeSeam", importlib.import_module(EXCHANGE_MODULE))
    current = module.exchange_directories
    if getattr(current, "is_test_fallback", False):
        return True
    refusal = _probe(Path(directory), probe)
    if refusal is None:
        return False
    if refusal not in _policy_errnos():
        raise OSError(refusal, os.strerror(refusal))
    fallback = _rename_exchange_fallback
    cast("_TestFallback", fallback).is_test_fallback = True
    module.exchange_directories = fallback
    return True


_MODE_ATTR = "_fs_exchange_fallback"


def pytest_configure(config):
    base = Path(str(getattr(config.option, "basetemp", "") or tempfile.gettempdir()))
    directory = base if base.is_dir() else Path(tempfile.gettempdir())
    setattr(config, _MODE_ATTR, install(directory))


def pytest_report_header(config):
    installed = getattr(config, _MODE_ATTR, None)
    if installed is None:
        return None
    mode = "fallback: host cannot RENAME_EXCHANGE directories" if installed else "real exchange"
    return f"fs exchange shim: {mode}"
