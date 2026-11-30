"""HTTP route handlers for execution-proof runs, cohort search and window/plateau reports.

Also serializes the discovered `StrategyPlugin` registry behind `/api/strategies`.
"""

from __future__ import annotations

import hashlib
import json
import threading
from collections.abc import Callable
from typing import Any

from moex_spread_lab.core.contracts import (
    InstrumentContext,
    plugin_is_builtin,
    plugin_ui_field_order,
)
from moex_spread_lab.core.settings import read_settings
from moex_spread_lab.core.timeframes import DEFAULT_TIMEFRAME
from moex_spread_lab.core.universe import CALENDAR_UNIVERSE, PAIR_UNIVERSE
from moex_spread_lab.data.lake.inputs_manifest import coverage_health
from moex_spread_lab.data.lake.iss_refresh import make_iss_fetcher
from moex_spread_lab.data.lake.refresh_orchestrator import (
    is_offline_only,
    read_last_refresh_report,
    run_refresh,
)
from moex_spread_lab.proof.cache.proof_result_cache import ProofResultCache
from moex_spread_lab.proof.proof_batch import checked_plateau
from moex_spread_lab.proof.proof_search import research_run
from moex_spread_lab.proof.proof_windows import window_summaries
from moex_spread_lab.proof.strategy_catalog import (
    get_proof_adapter_ids,
    get_strategy_registry,
)
from moex_spread_lab.strategies.pair_screener import ScreenerError

_REFRESH_LOCK = threading.Lock()

PROOF_POST_ROUTES = frozenset(
    {
        "/api/proof/run",
        "/api/proof/optimize",
        "/api/proof/plateau",
        "/api/proof/windows",
        "/api/data/refresh",
    }
)

# Add /api/bootstrap to GET routes
BOOTSTRAP_ROUTE = "/api/bootstrap"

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
        handler.emit_ndjson({"type": "result", "data": data})
    except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
        raise
    except (ValueError, OSError) as exc:
        handler.emit_ndjson({"type": "error", "error": str(exc)})
    except _UNEXPECTED_API_ERRORS as exc:
        handler.emit_ndjson({"type": "error", "error": _unexpected_error(exc)})
    return True, None


def strategy_registry_payload(*, timeframe: str = DEFAULT_TIMEFRAME) -> dict[str, Any]:
    """Serialize discovered `StrategyPlugin` schemas, fills, universes, and context specs."""
    registry = get_strategy_registry(refresh=True)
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
                }
                for tf in plugin.supported_timeframes
            }
        if PAIR_UNIVERSE in plugin.supported_universes:
            context_params[PAIR_UNIVERSE] = {
                tf: {
                    "quarterly": [
                        spec.to_dict()
                        for spec in plugin.parameter_schema(
                            InstrumentContext(
                                universe=PAIR_UNIVERSE, timeframe=tf, monthly=False
                            )
                        )
                    ],
                }
                for tf in plugin.supported_timeframes
            }
        items.append(
            {
                "id": plugin.id,
                "title": plugin.title,
                "description": plugin.description,
                "family": plugin.family,
                "supported_universes": plugin.supported_universes,
                "supported_timeframes": plugin.supported_timeframes,
                "parameter_schema": base_specs,
                "context_params": context_params,
                "adapted_id": adapted_ids.get(plugin.id),
                "ui_field_order": plugin_ui_field_order(plugin),
                "builtin": plugin_is_builtin(plugin),
            }
        )
    return {"items": items, "timeframe": timeframe}


def handle_get_proof(path: str, store: Any) -> tuple[bool, Any]:
    """Dispatch GET ``/api/proof/*`` routes over the loopback store."""
    if path == BOOTSTRAP_ROUTE:
        # Additive GET /api/bootstrap returns { settings, timeframes, strategies, catalog, coverage, dataset_epoch }
        settings = read_settings(store.root)
        payload = {
            "settings": settings.to_dict() if hasattr(settings, 'to_dict') else {},
            "timeframes": [],  # TODO: extract from store
            "strategies": strategy_registry_payload()["items"],
            "catalog": [],     # TODO: extract from store
            "coverage": {},    # TODO: extract from store
            "dataset_epoch": getattr(store, 'dataset_epoch', 'unknown')
        }
        return True, payload

    if path == "/api/proof/catalog":
        registry = get_strategy_registry(refresh=False)
        return True, {"items": [p.id for p in registry]}

    if path == "/api/proof/coverage":
        return True, coverage_health(store.inputs.root)

    if path == "/api/settings":
        settings = read_settings(store.root)
        return True, settings.to_dict() if hasattr(settings, 'to_dict') else {}

    if path == "/api/timeframes":
        return True, {"timeframes": [DEFAULT_TIMEFRAME]}

    if path == "/api/strategies":
        return True, strategy_registry_payload()

    return False, None


def _guarded_run(
    store: Any, lock: Any, fn: Callable, selection: Any, check_cancelled: Callable, run_and_send: Callable
) -> Any:
    if not lock.acquire(blocking=False):
        raise ScreenerError("Предыдущий расчёт ещё выполняется. Повторите через несколько секунд.")
    try:
        return run_and_send(lambda cb: fn(store, selection, check_cancelled, cb))
    finally:
        lock.release()


def _search_run(store: Any, selection: Any, check_cancelled: Callable, cb: Callable) -> Any:
    from moex_spread_lab.proof.proof_search import research_run
    return research_run(
        store.proof,
        selection,
        optimize=True,
        check_cancelled=check_cancelled,
        on_progress=cb,
    )


def handle_post_proof(
    path: str, selection: Any, store: Any, handler: Any
) -> tuple[bool, bool, Any]:
    """Dispatch POST ``/api/proof/*`` routes over the loopback request ``handler``."""

    if path not in PROOF_POST_ROUTES:
        return False, False, None
    if not isinstance(selection, dict):
        raise ScreenerError("выбор должен быть объектом")

    # Cross-epoch tab guard
    client_epoch = selection.pop("dataset_epoch", None)
    server_epoch = getattr(store, 'dataset_epoch', 'unknown')
    if client_epoch and client_epoch != server_epoch:
        handler.send_json(409, {"error": "dataset_epoch mismatch: client epoch differs from server epoch", "server_epoch": server_epoch})
        return True, True, None

    diagnostics = selection.pop("include_plateau", False) is True
    stream = handler.headers.get("X-Progress-Stream") == "1"
    check_connected = handler.check_connected
    stream_started = False

    # Initialize cache
    cache = ProofResultCache("data/analytics/proof-cache.sqlite")

    def run_and_send(fn: Callable[[Callable[[dict[str, Any]], None] | None], Any]) -> Any:
        nonlocal stream_started
        started, result = _run_and_send(handler, stream, fn)
        stream_started = stream_started or started
        return result

    # Check cache for /api/proof/run, /api/proof/windows, /api/proof/plateau
    if path in {"/api/proof/run", "/api/proof/windows", "/api/proof/plateau"}:
        mart_sha256 = selection.get("mart_sha256", "")
        math_code_digest = selection.get("math_code_digest", "")
        req_str = json.dumps(selection, sort_keys=True)
        req_hash = hashlib.sha256(req_str.encode()).hexdigest()
        
        cached_payload, cached_epoch = cache.get(mart_sha256, math_code_digest, selection, path)
        if cached_payload and cached_epoch == server_epoch:
            handler.send_json(200, cached_payload)
            return True, True, cached_payload

    if path in {"/api/proof/windows", "/api/proof/plateau"}:
        windows = path == "/api/proof/windows"
        result = _guarded_run(
            store,
            store.proof_windows_lock if windows else store.proof_profile_lock,
            window_summaries if windows else checked_plateau,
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
        # /api/proof/run
        result = run_and_send(
            lambda cb: research_run(
                store.proof,
                selection,
                optimize=False,
                include_plateau=diagnostics,
                check_cancelled=check_connected,
                on_progress=cb,
            )
        )
        # Store in cache if successful
        if result and "error" not in result:
            cache.set(mart_sha256, math_code_digest, selection, path, result, server_epoch)

    return True, stream_started, result
