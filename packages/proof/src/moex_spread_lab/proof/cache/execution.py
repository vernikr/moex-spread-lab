"""Bind persistent proof results to a verified input and calculation snapshot."""

from __future__ import annotations

import importlib.metadata
import os
import platform
import sqlite3
import sys
from collections.abc import Callable
from contextlib import suppress
from functools import lru_cache
from pathlib import Path
from typing import Any, cast

from moex_spread_lab.core._fastcore_loader import load_fastcore
from moex_spread_lab.core.code_digest import math_code_digest
from moex_spread_lab.core.contracts import plugin_is_builtin
from moex_spread_lab.core.settings import ResearchSettings
from moex_spread_lab.core.w0 import W0Error
from moex_spread_lab.strategies.mart_sources import require_mart

from ..strategy_catalog import get_strategy_registry
from .proof_result_cache import CachedJSON, ProofResultCache

_ENV_KEYS = (
    "MOEX_OFFLINE_ONLY",
    "MOEX_PROOF_REFERENCE_EVAL",
    "MOEX_PROOF_DISABLE_C",
    "MOEX_FASTCORE_SANITIZE",
    "MOEX_UI_SMOKE_TRIALS",
    "MOEX_PROOF_WORKERS",
    "MOEX_PROOF_FORCE_POOL",
)


@lru_cache(maxsize=1)
def runtime_signature() -> dict[str, Any]:
    """Capture dependency versions once at startup, never walking during a request."""
    return {
        "python": sys.version,
        "platform": platform.platform(),
        # A missing or failed C build silently falls back to Python; equal results
        # are a tested contract, not something a stored entry may assume.
        "fastcore": load_fastcore() is not None,
        "dependencies": {name: importlib.metadata.version(name) for name in ("pyarrow", "rustuna")},
    }


@lru_cache(maxsize=8)
def _cache(path: Path) -> ProofResultCache:
    return ProofResultCache(path)


def _has_unavailable(value: Any) -> bool:
    if isinstance(value, dict):
        mapping = cast("dict[str, Any]", value)
        return mapping.get("status") == "unavailable" or any(
            _has_unavailable(item) for item in mapping.values()
        )
    if isinstance(value, (tuple, list)):
        return any(_has_unavailable(item) for item in cast("list[Any]", value))
    return False


def _env_snapshot() -> dict[str, str | None]:
    """The environment variables that can change a cached proof result."""
    return {name: os.environ.get(name) for name in _ENV_KEYS}


def _verify_environment(snapshot: dict[str, str | None]) -> None:
    """Refuse a cached result computed under a different calculation environment."""
    if snapshot != _env_snapshot():
        raise W0Error("Calculation environment changed during proof calculation")


def _verify_snapshot(root: Path, epoch: str, registry: Any) -> None:
    if require_mart(root).digest != epoch:
        raise W0Error("Data Mart changed during proof calculation")
    if get_strategy_registry() is not registry:
        raise W0Error("Strategy registry changed during proof calculation")


def _execute_cached(
    root: Path,
    endpoint: str,
    selection: dict[str, Any],
    calculate: Callable[[ResearchSettings], dict[str, Any]],
    check_cancelled: Callable[[], None],
    *,
    cache_enabled: bool = True,
    encoded: bool = False,
) -> dict[str, Any] | CachedJSON:
    """Compute or reuse a result; uncertain plugins and unavailable rows are never cached."""
    epoch = require_mart(root).digest
    registry = get_strategy_registry()
    settings = ResearchSettings.load(root)
    environment = _env_snapshot()
    key = {
        "selection": selection,
        # Cached routes are deterministic proofs, plateaus and window readings: the
        # search-only preferences never reach them, so they must not split the key.
        "settings": settings.metadata(),
        "runtime": runtime_signature(),
        "environment": environment,
    }
    eligible = (
        cache_enabled
        and os.environ.get("MOEX_DERIVED_CACHE") != "0"
        and all(plugin_is_builtin(plugin) for plugin in registry)
    )
    code = math_code_digest()
    cache: ProofResultCache | None = None
    hit: dict[str, Any] | CachedJSON | None = None
    if eligible:
        try:
            cache = _cache(root / "data/analytics/proof-cache.sqlite")
            hit = (cache.get_encoded if encoded else cache.get)(epoch, code, key, endpoint)
        except (OSError, sqlite3.Error, ValueError, TypeError):
            cache = None
    check_cancelled()
    if hit is not None:
        _verify_snapshot(root, epoch, registry)
        _verify_environment(environment)
        return hit
    result = calculate(settings)
    check_cancelled()
    _verify_snapshot(root, epoch, registry)
    _verify_environment(environment)
    if (
        cache is not None
        and os.environ.get("MOEX_DERIVED_CACHE") != "0"
        and not _has_unavailable(result)
    ):
        with suppress(OSError, sqlite3.Error, ValueError, TypeError):
            cache.set(epoch, code, key, endpoint, result)
    return result


def execute_cached(
    root: Path,
    endpoint: str,
    selection: dict[str, Any],
    calculate: Callable[[ResearchSettings], dict[str, Any]],
    check_cancelled: Callable[[], None],
    *,
    cache_enabled: bool = True,
) -> dict[str, Any]:
    return cast(
        "dict[str, Any]",
        _execute_cached(
            root, endpoint, selection, calculate, check_cancelled, cache_enabled=cache_enabled
        ),
    )


def execute_cached_encoded(
    root: Path,
    endpoint: str,
    selection: dict[str, Any],
    calculate: Callable[[ResearchSettings], dict[str, Any]],
    check_cancelled: Callable[[], None],
    *,
    cache_enabled: bool = True,
) -> dict[str, Any] | CachedJSON:
    return _execute_cached(
        root,
        endpoint,
        selection,
        calculate,
        check_cancelled,
        cache_enabled=cache_enabled,
        encoded=True,
    )
