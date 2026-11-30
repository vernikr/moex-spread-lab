"""Capital-invariant windows-catalog materialization and <5 ms in-memory projection (#398)."""

from __future__ import annotations

import importlib.metadata
import json
import math
import os
import sys
from collections import OrderedDict
from collections.abc import Callable
from contextlib import suppress
from copy import deepcopy
from pathlib import Path
from threading import Lock
from typing import Any, Protocol, cast

from moex_spread_lab.core import code_digest as _code_digest
from moex_spread_lab.core.derived_cache import (
    derived_cache_enabled,
    fingerprint,
    load_bytes,
    store_bytes,
)
from moex_spread_lab.core.settings import (
    INITIAL_CAPITAL,
    MIN_DAILY_VOLUME,
    ResearchSettings,
)
from moex_spread_lab.core.timeframes import get_timeframe, timeframe_options
from moex_spread_lab.core.universe import CALENDAR_UNIVERSE, PAIR_UNIVERSE
from moex_spread_lab.core.w0 import W0Error, canonical_bytes
from moex_spread_lab.core.w0 import sha256_bytes as sha256_raw_bytes
from moex_spread_lab.data.iss.history_eligibility import history_eligibility_signature
from moex_spread_lab.data.lake.io import atomic_write_json, writer_lock
from moex_spread_lab.strategies.calendar.contracts import stress_ok
from moex_spread_lab.strategies.mart_sources import active_mart

CATALOG_CACHE_NAMESPACE = "proof-catalog"
WINDOWS_CATALOG_SCHEMA = "msl.windows-catalog.v1"
WINDOWS_CATALOG_REL = Path("data/analytics/windows-catalog.json")
WINDOWS_CATALOG_LOCK_REL = Path("data/analytics/.windows-catalog.lock")
MATERIALIZED_TIMEFRAMES = ("1d", "1h")

_TOP_OVERRIDE_KEYS = frozenset(
    {
        "dataset_epoch",
        "initial_capital_rub",
        "pair_screen",
        "timeframe",
        "timeframes",
        "universes",
    }
)

_CACHE_LOCK = Lock()
_BASE_CATALOG_CACHE: OrderedDict[str, dict[str, Any]] = OrderedDict()
_ROOT_BUILD_LOCKS: dict[str, Lock] = {}
_PLUGIN_ENV_STATE: dict[str, Any] = {"sig": None, "by_tf": {}}


class CatalogService(Protocol):
    """Attributes required to assemble ``/api/proof/catalog``."""

    root: Path
    calendar_data: Any
    screener_inputs: Any


BuildCatalogFn = Callable[[CatalogService, ResearchSettings], dict[str, Any]]


def _root_lock(root: Path) -> Lock:
    key = str(root.resolve())
    with _CACHE_LOCK:
        lock = _ROOT_BUILD_LOCKS.get(key)
        if lock is None:
            lock = Lock()
            _ROOT_BUILD_LOCKS[key] = lock
        return lock


def _discovery_env_sig() -> tuple[Any, ...]:
    path_mtimes: list[tuple[str, int]] = []
    for entry in sys.path:
        if not entry:
            continue
        with suppress(OSError):
            st = os.stat(entry)
            path_mtimes.append((entry, st.st_mtime_ns))
    return (id(importlib.metadata.entry_points), tuple(path_mtimes))


def discover_proof_plugins(timeframe: str) -> list[dict[str, Any]]:
    """Discover adapted drop-in strategy plugins and project timeframe support."""
    from moex_spread_lab.strategies.base import (
        carry_proof_plugin_ids,
        daily_pair_proof_plugin_ids,
    )
    from moex_spread_lab.strategies.registry import builtin_pair_strategies

    from . import strategy_catalog as _strategy_catalog

    env_sig = _discovery_env_sig()
    current_reg = _strategy_catalog.cached_strategy_registry()
    need_refresh = current_reg is None or _PLUGIN_ENV_STATE["sig"] != (env_sig, id(current_reg))
    if not need_refresh:
        with _CACHE_LOCK:
            if timeframe in _PLUGIN_ENV_STATE["by_tf"]:
                return cast("list[dict[str, Any]]", deepcopy(_PLUGIN_ENV_STATE["by_tf"][timeframe]))
    registry = (
        _strategy_catalog.get_strategy_registry(refresh=True)
        if need_refresh
        else cast(Any, current_reg)
    )
    adapted = daily_pair_proof_plugin_ids(registry) | carry_proof_plugin_ids(registry)
    builtins = builtin_pair_strategies()
    items = [
        {
            "id": p.strategy_id,
            "family_id": p.family_id,
            "label": p.label_ru,
            "adapter": getattr(p, "proof_adapter", None),
            "supported_fills": list(p.supported_fills),
            "requires_daily_bars": p.requires_daily_bars,
            "timeframe_supported": timeframe == "1d" or not p.requires_daily_bars,
            "parameters": [spec.to_dict() for spec in p.parameter_schema()],
        }
        for p in registry
        if p.strategy_id in adapted and p.strategy_id not in builtins
    ]
    with _CACHE_LOCK:
        full_sig = (_discovery_env_sig(), id(registry))
        if _PLUGIN_ENV_STATE["sig"] != full_sig:
            _PLUGIN_ENV_STATE["sig"] = full_sig
            _PLUGIN_ENV_STATE["by_tf"] = {}
        _PLUGIN_ENV_STATE["by_tf"][timeframe] = deepcopy(items)
    return items


def build_catalog(service: CatalogService, settings: ResearchSettings) -> dict[str, Any]:
    """Assemble full proof catalog payload for ``settings``."""
    spec = get_timeframe(settings.timeframe)
    calendar: dict[str, Any]
    try:
        if not spec.supports_calendar:
            raise W0Error(
                f"{spec.label}: календарный proof не поддерживается на выбранном интервале."
            )
        calendar = service.calendar_data.catalog(
            initial_capital=settings.initial_capital_rub, timeframe=settings.timeframe
        )
    except (W0Error, OSError) as exc:
        calendar = {
            "till": None,
            "min_daily_volume": MIN_DAILY_VOLUME,
            "strategies": [],
            "fills": [],
            "assets": [],
            "error": str(exc),
        }
    from moex_spread_lab.strategies.pair_screener import catalog as _pair_catalog

    pair = _pair_catalog(
        service.screener_inputs,
        initial_capital=settings.initial_capital_rub,
        timeframe=settings.timeframe,
    )
    pair["proof_plugins"] = discover_proof_plugins(settings.timeframe)
    return {
        **calendar,
        "initial_capital_rub": settings.initial_capital_rub,
        "timeframe": settings.timeframe,
        "timeframes": timeframe_options(),
        "universes": [CALENDAR_UNIVERSE, PAIR_UNIVERSE],
        "pair_screen": pair,
    }


def _pair_margin_projection(
    margin: float | None, initial_capital: object
) -> tuple[float | None, float | None, bool | None]:
    if isinstance(initial_capital, bool) or not isinstance(initial_capital, (int, float)):
        return None, None, None
    cap = float(initial_capital)
    if margin is None or not math.isfinite(cap) or cap <= 0:
        return None, None, None
    return (
        round(margin / cap * 100, 2),
        margin,
        stress_ok(margin, initial_capital=cap),
    )


def _strip_capital_fields(built: dict[str, Any]) -> dict[str, Any]:
    calendar_base = {k: deepcopy(v) for k, v in built.items() if k not in _TOP_OVERRIDE_KEYS}
    for asset_block in calendar_base.get("assets", []):
        for win in asset_block.get("windows", []):
            win.pop("passes_capital_screen", None)
    pair_base = deepcopy(built["pair_screen"])
    pair_base.pop("proof_plugins", None)
    for entry in pair_base.get("pairs", []):
        entry.pop("current_margin_pct", None)
        entry.pop("passes_capital_screen", None)
    return {"calendar": calendar_base, "pair_screen": pair_base}


def _project_calendar(cal_base: dict[str, Any], initial_capital: float) -> dict[str, Any]:
    projected = {k: v for k, v in cal_base.items() if k != "assets"}
    projected["assets"] = [
        {
            **asset_block,
            "windows": [
                {
                    **win,
                    "passes_capital_screen": stress_ok(
                        win["max_pair_margin_rub"], initial_capital=initial_capital
                    ),
                }
                for win in asset_block.get("windows", [])
            ],
        }
        for asset_block in cal_base.get("assets", [])
    ]
    return projected


def _project_pair_screen(
    pair_base: dict[str, Any], timeframe: str, initial_capital: float
) -> dict[str, Any]:
    projected = {k: v for k, v in pair_base.items() if k != "pairs"}
    pairs: list[dict[str, Any]] = []
    for entry in pair_base.get("pairs", []):
        pct, margin, passes = _pair_margin_projection(
            entry.get("max_pair_margin_rub"), initial_capital
        )
        pairs.append(
            {
                **entry,
                "current_margin_pct": pct,
                "max_pair_margin_rub": margin,
                "passes_capital_screen": passes,
            }
        )
    projected["pairs"] = pairs
    projected["proof_plugins"] = discover_proof_plugins(timeframe)
    return projected


def project_base_catalog(
    base_doc: dict[str, Any], settings: ResearchSettings, mart_sha256: str
) -> dict[str, Any]:
    """Project capital-invariant ``base_doc`` for ``settings`` in < 5 ms."""
    tf_entry = cast("dict[str, Any]", base_doc["timeframes"][settings.timeframe])
    calendar = _project_calendar(tf_entry["calendar"], settings.initial_capital_rub)
    pair = _project_pair_screen(
        tf_entry["pair_screen"], settings.timeframe, settings.initial_capital_rub
    )
    payload = {
        **calendar,
        "dataset_epoch": mart_sha256,
        "initial_capital_rub": settings.initial_capital_rub,
        "timeframe": settings.timeframe,
        "timeframes": timeframe_options(),
        "universes": [CALENDAR_UNIVERSE, PAIR_UNIVERSE],
        "pair_screen": pair,
    }
    return cast("dict[str, Any]", json.loads(canonical_bytes(payload)))


def _cache_put_base(raw_sha: str, doc: dict[str, Any]) -> None:
    with _CACHE_LOCK:
        _BASE_CATALOG_CACHE[raw_sha] = doc
        _BASE_CATALOG_CACHE.move_to_end(raw_sha)
        while len(_BASE_CATALOG_CACHE) > 16:
            _BASE_CATALOG_CACHE.popitem(last=False)


def _parse_base_bytes(raw: bytes) -> dict[str, Any] | None:
    raw_sha = sha256_raw_bytes(raw)
    with _CACHE_LOCK:
        cached = _BASE_CATALOG_CACHE.get(raw_sha)
        if cached is not None:
            _BASE_CATALOG_CACHE.move_to_end(raw_sha)
            return cached
    try:
        parsed: object = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(parsed, dict):
        return None
    doc = cast("dict[str, Any]", parsed)
    if doc.get("schema_version") != WINDOWS_CATALOG_SCHEMA or not isinstance(
        doc.get("timeframes"), dict
    ):
        return None
    _cache_put_base(raw_sha, doc)
    return doc


def _read_valid_base_catalog(
    root: Path, mart_sha256: str, code_digest: str
) -> dict[str, Any] | None:
    try:
        raw = (root / WINDOWS_CATALOG_REL).read_bytes()
    except OSError:
        return None
    doc = _parse_base_bytes(raw)
    if doc is None:
        return None
    if doc.get("mart_sha256") != mart_sha256 or doc.get("math_code_digest") != code_digest:
        return None
    tf_map = cast("dict[str, Any]", doc["timeframes"])
    if not all(tf in tf_map for tf in MATERIALIZED_TIMEFRAMES):
        return None
    return doc


def _materialize_base_catalog(
    service: CatalogService,
    mart_sha256: str,
    code_digest: str,
    build_fn: BuildCatalogFn,
) -> dict[str, Any]:
    tf_map = {
        tf: _strip_capital_fields(
            build_fn(service, ResearchSettings(timeframe=tf, initial_capital_rub=INITIAL_CAPITAL))
        )
        for tf in MATERIALIZED_TIMEFRAMES
    }
    doc = {
        "schema_version": WINDOWS_CATALOG_SCHEMA,
        "mart_sha256": mart_sha256,
        "math_code_digest": code_digest,
        "timeframes": tf_map,
    }
    return cast("dict[str, Any]", json.loads(canonical_bytes(doc)))


def _mart_catalog_payload(
    service: CatalogService,
    settings: ResearchSettings,
    mart_sha256: str,
    build_fn: BuildCatalogFn,
) -> dict[str, Any]:
    if settings.timeframe not in MATERIALIZED_TIMEFRAMES or not (
        derived_cache_enabled() and getattr(service.calendar_data, "offline", True)
    ):
        built = build_fn(service, settings)
        built["dataset_epoch"] = mart_sha256
        return cast("dict[str, Any]", json.loads(canonical_bytes(built)))
    code_digest = _code_digest.math_code_digest()
    hit = _read_valid_base_catalog(service.root, mart_sha256, code_digest)
    if hit is not None:
        return project_base_catalog(hit, settings, mart_sha256)
    with _root_lock(service.root), writer_lock(service.root / WINDOWS_CATALOG_LOCK_REL):
        hit = _read_valid_base_catalog(service.root, mart_sha256, code_digest)
        if hit is not None:
            return project_base_catalog(hit, settings, mart_sha256)
        base_doc = _materialize_base_catalog(service, mart_sha256, code_digest, build_fn)
        with suppress(OSError):
            atomic_write_json(service.root / WINDOWS_CATALOG_REL, base_doc)
    return project_base_catalog(base_doc, settings, mart_sha256)


def _legacy_catalog_payload(
    service: CatalogService, settings: ResearchSettings, build_fn: BuildCatalogFn
) -> dict[str, Any]:
    key = None
    cache_dirs = tuple(
        service.root / "data" / name
        for name in (
            "spread-history-cache",
            "carry-history-cache",
            "carry-screen-history-cache",
        )
    )
    freshness = ""
    if derived_cache_enabled() and getattr(service.calendar_data, "offline", True):
        freshness = history_eligibility_signature(cache_dirs)
        parts = (settings.timeframe, str(settings.initial_capital_rub), freshness)
        key = fingerprint(service.root, CATALOG_CACHE_NAMESPACE, parts)
        cached = load_bytes(service.root, key)
        if cached is not None:
            try:
                hit = json.loads(cached)
            except ValueError:
                hit = None
            if isinstance(hit, dict) and freshness == history_eligibility_signature(cache_dirs):
                return cast("dict[str, Any]", hit)
            key = None
    payload = build_fn(service, settings)
    raw = canonical_bytes(payload)
    normalized = cast("dict[str, Any]", json.loads(raw))
    if key is not None:
        with suppress(OSError):
            store_bytes(service.root, key, raw)
    return normalized


def resolve_catalog_payload(
    service: CatalogService, settings: ResearchSettings, *, build_fn: BuildCatalogFn
) -> dict[str, Any]:
    """Return proof catalog via materialized mart artifact or legacy derived cache."""
    mart = active_mart(service.root)
    if mart is not None:
        return _mart_catalog_payload(service, settings, mart.digest, build_fn)
    return _legacy_catalog_payload(service, settings, build_fn)
