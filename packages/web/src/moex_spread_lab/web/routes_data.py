"""Bootstrap, registry, coverage and global-refresh routes for the workbench."""

from __future__ import annotations

import threading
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
from moex_spread_lab.proof.strategy_catalog import get_proof_adapter_ids, get_strategy_registry
from moex_spread_lab.strategies.mart_sources import require_mart
from moex_spread_lab.strategies.pair_screener import ScreenerError

from .api_responses import respond
from .request_locks import acquire_request_lock

DATA_POST_ROUTES = frozenset({"/api/data/refresh"})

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


def _settings_timeframe(root: Any) -> str:
    try:
        timeframe = read_settings(root)["timeframe"]
        return timeframe if isinstance(timeframe, str) else DEFAULT_TIMEFRAME
    except (ValueError, OSError, KeyError):
        return DEFAULT_TIMEFRAME


def handle_get_data(path: str, store: Any) -> tuple[bool, Any]:
    """Dispatch bootstrap, refresh-status, coverage and strategy-schema reads."""
    if path == "/api/bootstrap":
        return True, bootstrap_payload(store)
    if path == "/api/proof/coverage":
        timeframe = _settings_timeframe(store.inputs.root)
        mart = require_mart(store.inputs.root)
        return True, coverage_health_from_mart(store.inputs.root, mart, timeframe=timeframe)
    if path == "/api/data/refresh/status":
        return True, {
            "offline_only": is_offline_only(),
            "last_report": read_last_refresh_report(store.inputs.root),
            "running": store.refresh_lock.locked(),
            "coverage": coverage_health(store.inputs.root),
        }
    if path == "/api/strategies":
        timeframe = _settings_timeframe(store.inputs.root)
        return True, strategy_registry_payload(timeframe=timeframe)
    return False, None


def handle_post_data(path: str, selection: Any, store: Any, handler: Any) -> bool:
    """Dispatch the global refresh, retaining its single-flight and NDJSON contracts."""
    if path not in DATA_POST_ROUTES:
        return False
    if not isinstance(selection, dict):
        raise ScreenerError("выбор должен быть объектом")
    check_connected = handler.check_connected
    stream = handler.headers.get("X-Progress-Stream") == "1"
    with acquire_request_lock(store.refresh_lock) as acquired:
        if not acquired:
            handler.send_json(409, {"error": "Обновление данных уже выполняется."})
            return True
        respond(
            handler,
            lambda on_progress: run_refresh(
                store.inputs.root,
                make_iss_fetcher(store.inputs.root, check_cancelled=check_connected),
                on_progress=on_progress,
                check_cancelled=check_connected,
            ),
            stream=stream,
        )
    return True
