"""Shared API error mapping and JSON/NDJSON response execution."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from moex_spread_lab.proof.cache.proof_result_cache import CachedJSON

_UNEXPECTED_API_ERRORS = (RuntimeError, TypeError, AttributeError, LookupError, ArithmeticError)
_CONNECTION_ERRORS = (ConnectionAbortedError, ConnectionResetError, BrokenPipeError)


def _unexpected_error(exc: Exception) -> str:
    return f"{type(exc).__name__}: {exc}"[:500]


def respond_error(handler: Any, exc: Exception, *, stream: bool = False) -> None:
    """Send the established JSON error or an NDJSON error record for one failure."""
    if isinstance(exc, _CONNECTION_ERRORS):
        handler.close_connection = True
        return
    if isinstance(exc, (ValueError, OSError)):
        status, message = 400, str(exc)
    elif isinstance(exc, _UNEXPECTED_API_ERRORS):
        status, message = 500, _unexpected_error(exc)
    else:
        raise exc
    if stream:
        handler.emit_ndjson({"type": "error", "error": message})
    else:
        handler.send_json(status, {"error": message})


def respond(
    handler: Any,
    action: Callable[[Callable[[dict[str, Any]], None] | None], Any],
    *,
    stream: bool = False,
) -> None:
    """Run an API action and serialize success or failure through one response path."""
    if stream:
        handler.start_ndjson()

        def send_progress(event: dict[str, Any]) -> None:
            handler.emit_ndjson({"type": "progress", **event})

        on_progress: Callable[[dict[str, Any]], None] | None = send_progress
    else:
        on_progress = None
    try:
        result = action(on_progress)
    except _CONNECTION_ERRORS as exc:
        respond_error(handler, exc, stream=stream)
        return
    except (ValueError, OSError, *_UNEXPECTED_API_ERRORS) as exc:
        respond_error(handler, exc, stream=stream)
        return
    if stream:
        if isinstance(result, CachedJSON):
            handler.emit_ndjson_cached(result)
        else:
            handler.emit_ndjson({"type": "result", "data": result})
    else:
        handler.send_json(200, result)
