"""HTTP route handlers for execution-proof runs, cohort search and window/plateau reports.

Also serializes the discovered `StrategyPlugin` registry behind `/api/strategies`.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any, cast

from moex_spread_lab.core.contracts import (
    InstrumentContext,
    plugin_is_builtin,
    plugin_ui_field_order,
)
from moex_spread_lab.core.settings import ResearchSettings, read_settings
from moex_spread_lab.core.timeframes import DEFAULT_TIMEFRAME, timeframe_options
from moex_spread_lab.core.universe import CALENDAR_UNIVERSE, PAIR_UNIVERSE
from moex_spread_lab.core.w0 import W0Error
from moex_spread_lab.data.lake.inputs_manifest import coverage_health, coverage_health_from_mart
from moex_spread_lab.data.lake.iss_refresh import make_iss_fetcher
from moex_spread_lab.data.lake.refresh_orchestrator import (
    is_offline_only,
    read_last_refresh_report,
    run_refresh,
)
from moex_spread_lab.proof.cache.execution import execute_cached_encoded
from moex_spread_lab.proof.cache.proof_result_cache import CachedJSON
from moex_spread_lab.proof.proof_batch import checked_plateau
from moex_spread_lab.proof.proof_search import research_run, single_plateau
from moex_spread_lab.proof.proof_windows import window_summaries
from moex_spread_lab.proof.strategy_catalog import (
    get_proof_adapter_ids,
    get_strategy_registry,
)
from moex_spread_lab.proof.window_context import window_context
from moex_spread_lab.strategies.mart_sources import active_mart, require_mart
from moex_spread_lab.strategies.pair_screener import ScreenerError

_REFRESH_LOCK = threading.Lock()

PROOF_POST_ROUTES = frozenset(
    {
        "/api/proof/run",
        "/api/proof/context",
        "/api/proof/optimize",
        "/api/proof/plateau",
        "/api/proof/windows",
        "/api/data/refresh",
    }
)
LARGE_PROOF_POST_ROUTES = frozenset(
    {
        "/api/proof/optimize",
        "/api/proof/plateau",
        "/api/proof/windows",
    }
)


_UNEXPECTED_API_ERRORS = (RuntimeError, TypeError, AttributeError, LookupError, ArithmeticError)


def _unexpected_error(exc: Exception) -> str:
    message = f"{type(exc).__name__}: {exc}"
    return message[:500]


def _run_and_send(
    handler: Any, stream: bool, fn: Callable[[Callable[[dict[str, Any]], None] | None], Any]
) -> tuple[bool, Any]:
    if not stream:
        return False, fn(None)
    handler.start_ndjson()
    try:
        data = fn(lambda ev: handler.emit_ndjson({"type": "progress", **ev}))
        if isinstance(data, CachedJSON):
            handler.emit_ndjson_cached(data)
        else:
            handler.emit_ndjson({"type": "result", "data": data})
    except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
        raise
    except (ValueError, OSError) as exc:
        handler.emit_ndjson({"type": "error", "error": str(exc)})
    except _UNEXPECTED_API_ERRORS as exc:
        handler.emit_ndjson({"type": "error", "error": _unexpected_error(exc)})
    return True, None


_REGISTRY_PAYLOADS: dict[str, tuple[object, dict[str, Any]]] = {}
_REGISTRY_PAYLOADS_LOCK = threading.Lock()


def strategy_registry_payload(*, timeframe: str = DEFAULT_TIMEFRAME) -> dict[str, Any]:
    """Serialized registry for ``timeframe``, built once per registry object (#485).

    The registry object changes whenever discovery is refreshed, so a cached payload
    can never outlive its plugins. Callers serialize the payload and must not mutate it.
    """
    registry = get_strategy_registry()
    with _REGISTRY_PAYLOADS_LOCK:
        cached = _REGISTRY_PAYLOADS.get(timeframe)
    if cached is not None and cached[0] is registry:
        return cached[1]
    payload = _build_registry_payload(registry, timeframe)
    with _REGISTRY_PAYLOADS_LOCK:
        _REGISTRY_PAYLOADS[timeframe] = (registry, payload)
    return payload


def _build_registry_payload(registry: Any, timeframe: str) -> dict[str, Any]:
    """Serialize discovered ``StrategyPlugin`` schemas, fills, universes, and context specs."""
    adapted_ids = get_proof_adapter_ids(registry)
    items: list[dict[str, Any]] = []
    for plugin in registry:
        base_specs = [spec.to_dict() for spec in plugin.parameter_schema()]
        context_params: dict[str, Any] = {}
        if CALENDAR_UNIVERSE in plugin.supported_universes:
            context_params[CALENDAR_UNIVERSE] = {
                tf: {
                    "quarterly": [
                        spec.to_dict()
                        for spec in plugin.parameter_schema(
                            InstrumentContext(
                                universe=CALENDAR_UNIVERSE, timeframe=tf, monthly=False
                            )
                        )
                    ],
                    "monthly": [
                        spec.to_dict()
                        for spec in plugin.parameter_schema(
                            InstrumentContext(
                                universe=CALENDAR_UNIVERSE, timeframe=tf, monthly=True
                            )
                        )
                    ],
                }
                for tf in ("1d", "1h")
            }
        if PAIR_UNIVERSE in plugin.supported_universes:
            context_params[PAIR_UNIVERSE] = {
                tf: {
                    "default": [
                        spec.to_dict()
                        for spec in plugin.parameter_schema(
                            InstrumentContext(universe=PAIR_UNIVERSE, timeframe=tf)
                        )
                    ]
                }
                for tf in ("1d", "1h")
            }
        ui_order = list(plugin_ui_field_order(plugin, tuple(spec["name"] for spec in base_specs)))
        items.append(
            {
                "id": plugin.strategy_id,
                "family_id": plugin.family_id,
                "label": plugin.label_ru,
                "short_label": plugin.short_label_ru,
                "supported_universes": sorted(plugin.supported_universes),
                "supported_fills": list(plugin.supported_fills),
                "requires_daily_bars": bool(plugin.requires_daily_bars),
                "timeframe_supported": timeframe == "1d" or not bool(plugin.requires_daily_bars),
                "proof_adapter": getattr(plugin, "proof_adapter", None),
                "proof_enabled": plugin.strategy_id in adapted_ids,
                "is_builtin": plugin_is_builtin(plugin),
                "ui_order": ui_order,
                "parameters": base_specs,
                "context_parameters": context_params,
            }
        )
    return {
        "schema_version": "strategy-registry.v1",
        "timeframe": timeframe,
        "strategies": items,
    }


def bootstrap_payload(store: Any) -> dict[str, Any]:
    """Assemble one snapshot bound to a validated mart and research settings."""
    root = store.inputs.root
    mart = require_mart(root)
    settings = read_settings(root)
    snapshot = ResearchSettings(**cast("dict[str, Any]", settings))
    catalog = store.proof.catalog(snapshot)
    if catalog.get("dataset_epoch") != mart.digest:
        raise W0Error("Поколение каталога не совпадает с Data Mart.")
    return {
        "settings": settings,
        "timeframes": timeframe_options(),
        "strategies": strategy_registry_payload(timeframe=snapshot.timeframe),
        "catalog": catalog,
        "coverage": coverage_health_from_mart(root, mart, timeframe=snapshot.timeframe),
        "dataset_epoch": mart.digest,
    }


def handle_get_proof(path: str, store: Any) -> tuple[bool, Any]:
    """Dispatch GET ``/api/proof/catalog``, ``/api/proof/coverage`` and ``/api/strategies``."""
    if path == "/api/bootstrap":
        return True, bootstrap_payload(store)
    if path == "/api/proof/catalog":
        require_mart(store.inputs.root)
        return True, store.proof.catalog()
    if path == "/api/proof/coverage":
        try:
            timeframe = read_settings(store.inputs.root)["timeframe"]
            tf = timeframe if isinstance(timeframe, str) else DEFAULT_TIMEFRAME
        except (ValueError, OSError, KeyError):
            tf = DEFAULT_TIMEFRAME
        mart = require_mart(store.inputs.root)
        return True, coverage_health_from_mart(store.inputs.root, mart, timeframe=tf)
    if path == "/api/data/refresh/status":
        return True, {
            "offline_only": is_offline_only(),
            "last_report": read_last_refresh_report(store.inputs.root),
            "running": _REFRESH_LOCK.locked(),
            "coverage": coverage_health(store.inputs.root),
        }
    if path == "/api/strategies":
        try:
            timeframe = read_settings(store.inputs.root)["timeframe"]
            tf = timeframe if isinstance(timeframe, str) else DEFAULT_TIMEFRAME
        except (ValueError, OSError, KeyError):
            tf = DEFAULT_TIMEFRAME
        return True, strategy_registry_payload(timeframe=tf)
    return False, None


def _guarded_run(
    store: Any,
    lock: Any,
    read: Callable[..., Any],
    endpoint: str,
    selection: Any,
    check_connected: Callable[[], None],
    send: Callable[[Callable[[Callable[[dict[str, Any]], None] | None], Any]], Any],
) -> Any:
    """Run one expensive read behind its store lock, aborting on client cancellation."""
    while not lock.acquire(timeout=0.15):
        check_connected()
    try:
        check_connected()
        return send(
            lambda cb: execute_cached_encoded(
                store.inputs.root,
                endpoint,
                selection,
                lambda settings: read(
                    store.proof,
                    selection,
                    settings_override=settings,
                    check_cancelled=check_connected,
                    on_progress=cb,
                ),
                check_connected,
            )
        )
    finally:
        lock.release()


def _search_run(
    store: Any,
    selection: Any,
    check_connected: Callable[[], None],
    on_progress: Callable[[dict[str, Any]], None] | None,
) -> dict[str, Any]:
    """Optimize a cohort and persist the winner for the picker."""
    result = research_run(
        store.proof,
        selection,
        optimize=True,
        check_cancelled=check_connected,
        on_progress=on_progress,
    )
    if result.get("run_id"):
        store.save_proof_search(result)
    return result


def _check_epoch(path: str, selection: Any, store: Any, handler: Any) -> bool:
    if not isinstance(selection, dict):
        raise ScreenerError("выбор должен быть объектом")
    if not path.startswith("/api/proof/"):
        return True
    if "dataset_epoch" not in selection:
        require_mart(store.inputs.root)
        return True
    claimed = selection.pop("dataset_epoch")
    mart = active_mart(store.inputs.root)
    epoch = mart.digest if mart is not None else None
    if epoch is None or claimed != epoch:
        handler.send_json(409, {"error": "dataset_epoch mismatch", "server_epoch": epoch})
        return False
    return True


def _profile_reader(path: str, selection: dict[str, Any]) -> tuple[bool, Callable[..., Any], str]:
    if path == "/api/proof/windows":
        return True, window_summaries, path
    if selection.get("scope") == "single":
        selection.pop("scope")
        return False, single_plateau, path + "#single"
    return False, checked_plateau, path


def handle_post_proof(
    path: str, selection: Any, store: Any, handler: Any
) -> tuple[bool, bool, Any]:
    """Dispatch POST ``/api/proof/*`` routes over the loopback request ``handler``.

    Returns ``(handled, response_already_sent, result_payload)``.
    """
    if path not in PROOF_POST_ROUTES:
        return False, False, None
    if not _check_epoch(path, selection, store, handler):
        return True, True, None
    diagnostics = selection.pop("include_plateau", False) is True
    stream = handler.headers.get("X-Progress-Stream") == "1"
    check_connected = handler.check_connected
    stream_started = False

    def run_and_send(fn: Callable[[Callable[[dict[str, Any]], None] | None], Any]) -> Any:
        nonlocal stream_started
        started, result = _run_and_send(handler, stream, fn)
        stream_started = stream_started or started
        return result

    if path == "/api/proof/context":
        result = window_context(store.proof, selection)
    elif path in {"/api/proof/windows", "/api/proof/plateau"}:
        windows, reader, endpoint = _profile_reader(path, selection)
        result = _guarded_run(
            store,
            store.proof_windows_lock if windows else store.proof_profile_lock,
            reader,
            endpoint,
            selection,
            check_connected,
            run_and_send,
        )
    elif path == "/api/data/refresh":
        if not _REFRESH_LOCK.acquire(blocking=False):
            handler.send_json(409, {"error": "Обновление данных уже выполняется."})
            return True, True, None
        try:
            result = run_and_send(
                lambda cb: run_refresh(
                    store.inputs.root,
                    make_iss_fetcher(store.inputs.root, check_cancelled=check_connected),
                    on_progress=cb,
                    check_cancelled=check_connected,
                )
            )
        finally:
            _REFRESH_LOCK.release()
    elif path == "/api/proof/optimize":
        if not store.proof_search_lock.acquire(blocking=False):
            handler.send_json(
                409,
                {"error": "Предыдущий подбор ещё выполняется. Повторите через несколько секунд."},
            )
            return True, True, None
        try:
            result = run_and_send(lambda cb: _search_run(store, selection, check_connected, cb))
        finally:
            store.proof_search_lock.release()
    else:
        result = run_and_send(
            lambda cb: execute_cached_encoded(
                store.inputs.root,
                path,
                selection,
                lambda settings: research_run(
                    store.proof,
                    selection,
                    optimize=False,
                    settings_override=settings,
                    include_plateau=diagnostics,
                    check_cancelled=check_connected,
                    on_progress=cb,
                ),
                check_connected,
                cache_enabled=not diagnostics,
            )
        )
    return True, stream_started, result
