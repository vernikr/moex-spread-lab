"""GET/POST dispatch for the loopback server's API routes and static assets.

`dispatch_get` answers API reads and static assets; `dispatch_post` validates the body
and hands requests to settings, data, diagnostics or proof handlers. Settings and
timeframe routes live here; bootstrap, schemas, coverage and global refresh live in
`routes_data`, proof execution in `routes_proof`, and loopback diagnostics in `routes_dev`.
"""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import urlsplit

from moex_spread_lab.core.constants import DISPATCH_MAX_BODY, DISPATCH_SMALL_BODY
from moex_spread_lab.core.settings import read_settings, save_settings
from moex_spread_lab.core.timeframes import timeframe_options
from moex_spread_lab.core.w0 import W0Error
from moex_spread_lab.proof.search_configuration import validate_search_settings
from moex_spread_lab.strategies.pair_screener import ScreenerError

from .api_responses import _UNEXPECTED_API_ERRORS, respond, respond_error
from .routes_data import DATA_POST_ROUTES, handle_get_data, handle_post_data
from .routes_dev import health, probe
from .routes_proof import (
    LARGE_PROOF_POST_ROUTES,
    PROOF_POST_ROUTES,
    handle_get_proof,
    handle_post_proof,
)

ALL_POST_ROUTES = (
    frozenset({"/api/settings", "/api/dev/probe"}) | DATA_POST_ROUTES | PROOF_POST_ROUTES
)


def handle_get_settings(path: str, store: Any) -> tuple[bool, Any]:
    """Dispatch GET settings/timeframes routes. Returns ``(handled, payload)``."""
    if path == "/api/settings":
        return True, read_settings(store.inputs.root)
    if path == "/api/timeframes":
        return True, timeframe_options()
    return False, None


def handle_post_settings(path: str, selection: Any, store: Any) -> tuple[bool, Any]:
    """Dispatch POST ``/api/settings``. Returns ``(handled, payload)``."""
    if path == "/api/settings":
        with store.settings_and_search_history_lock:
            return True, save_settings(
                store.inputs.root, selection, validate=validate_search_settings
            )
    return False, None


def dispatch_get(handler: Any, store: Any, path: str) -> None:
    """Answer one GET: static asset, then the settings and proof API reads."""
    if path == "/api/dev/health":
        handler.send_json(200, health(store, handler.server_port()))
        return
    if handler.serve_static(path):
        return
    try:
        for reader in (
            lambda: handle_get_settings(path, store),
            lambda: handle_get_data(path, store),
            lambda: handle_get_proof(path, store),
        ):
            handled, payload = reader()
            if handled:
                handler.send_json(200, payload)
                return
    except (W0Error, ValueError, OSError) as exc:
        respond_error(handler, exc)
        return
    except _UNEXPECTED_API_ERRORS as exc:
        respond_error(handler, exc)
        return
    handler.send_json(404, {"error": "not found"})


def _declared_body_size(handler: Any) -> int:
    try:
        return int(handler.headers.get("Content-Length", "0"))
    except ValueError:
        return 0


def _read_selection(handler: Any, path: str) -> Any:
    media_type = handler.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
    if media_type != "application/json":
        handler.drain_body(_declared_body_size(handler))
        raise _UnsupportedMediaType
    size = int(handler.headers.get("Content-Length", "0"))
    limit = (
        DISPATCH_MAX_BODY
        if path in LARGE_PROOF_POST_ROUTES or path == "/api/dev/probe"
        else DISPATCH_SMALL_BODY
    )
    if not 0 < size <= limit:
        handler.drain_body(size)
        raise ScreenerError(f"размер запроса должен быть 1–{limit} байт")
    return json.loads(handler.rfile.read(size))


class _UnsupportedMediaType(Exception):
    """Raised when the POST body is not declared as JSON."""


def dispatch_post(handler: Any, store: Any, path: str) -> None:
    """Answer one POST with validated framing, then the first route that handles it."""
    if path not in ALL_POST_ROUTES:
        handler.drain_body(_declared_body_size(handler))
        handler.send_json(404, {"error": "not found"})
        return
    try:
        selection = _read_selection(handler, path)
        if path == "/api/dev/probe":
            respond(handler, lambda _progress: probe(store, selection, handler.check_connected))
            return
        if path == "/api/settings":
            respond(handler, lambda _progress: handle_post_settings(path, selection, store)[1])
            return
        if handle_post_data(path, selection, store, handler):
            return
        if not handle_post_proof(path, selection, store, handler):
            handler.send_json(404, {"error": "not found"})
    except _UnsupportedMediaType:
        handler.send_json(415, {"error": "JSON body required"})
    except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError) as exc:
        respond_error(handler, exc)
    except (ValueError, OSError) as exc:
        respond_error(handler, exc)
    except _UNEXPECTED_API_ERRORS as exc:
        respond_error(handler, exc)


def split_path(raw_path: str) -> str:
    return urlsplit(raw_path).path
