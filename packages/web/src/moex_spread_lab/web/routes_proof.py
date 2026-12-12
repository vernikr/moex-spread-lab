"""HTTP route handlers for proof catalog, runs, cohort search and window/plateau reports."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from moex_spread_lab.proof.cache.execution import execute_cached_encoded
from moex_spread_lab.proof.proof_batch import checked_plateau
from moex_spread_lab.proof.proof_search import research_run, single_plateau
from moex_spread_lab.proof.proof_windows import window_summaries
from moex_spread_lab.proof.window_context import window_context
from moex_spread_lab.strategies.mart_sources import active_mart, require_mart
from moex_spread_lab.strategies.pair_screener import ScreenerError

from .api_responses import _UNEXPECTED_API_ERRORS, respond, respond_error
from .request_locks import acquire_request_lock

PROOF_POST_ROUTES = frozenset(
    {
        "/api/proof/run",
        "/api/proof/context",
        "/api/proof/optimize",
        "/api/proof/plateau",
        "/api/proof/windows",
    }
)
LARGE_PROOF_POST_ROUTES = frozenset(
    {
        "/api/proof/optimize",
        "/api/proof/plateau",
        "/api/proof/windows",
    }
)


def handle_get_proof(path: str, store: Any) -> tuple[bool, Any]:
    """Dispatch the proof catalog read."""
    if path == "/api/proof/catalog":
        require_mart(store.inputs.root)
        return True, store.proof.catalog()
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
    with acquire_request_lock(lock, check_cancelled=check_connected):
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


@dataclass(frozen=True)
class _EpochVerdict:
    valid: bool
    server_epoch: str | None
    error: str | None = None


@dataclass(frozen=True)
class _ProfileRoute:
    windows: bool
    reader: Callable[..., Any]
    endpoint: str
    selection: dict[str, Any]


def _check_epoch(path: str, selection: Any, server_epoch: str | None) -> _EpochVerdict:
    """Compare a supplied proof epoch to a caller-resolved server epoch without I/O."""
    if not isinstance(selection, dict):
        return _EpochVerdict(False, server_epoch, "выбор должен быть объектом")
    if not path.startswith("/api/proof/") or "dataset_epoch" not in selection:
        return _EpochVerdict(True, server_epoch)
    return _EpochVerdict(
        server_epoch is not None and selection["dataset_epoch"] == server_epoch, server_epoch
    )


def _profile_reader(path: str, selection: dict[str, Any]) -> _ProfileRoute:
    """Select a profile reader and normalized request without mutating its input."""
    if path == "/api/proof/windows":
        return _ProfileRoute(True, window_summaries, path, selection.copy())
    if selection.get("scope") == "single":
        clean_selection = {key: value for key, value in selection.items() if key != "scope"}
        return _ProfileRoute(False, single_plateau, path + "#single", clean_selection)
    return _ProfileRoute(False, checked_plateau, path, selection.copy())


def _validated_selection(
    path: str, selection: Any, store: Any, handler: Any
) -> dict[str, Any] | None:
    if not isinstance(selection, dict):
        verdict = _check_epoch(path, selection, None)
        respond_error(handler, ScreenerError(verdict.error or "выбор должен быть объектом"))
        return None
    request_selection = selection.copy()
    try:
        server_epoch = None
        if path.startswith("/api/proof/"):
            if "dataset_epoch" in request_selection:
                mart = active_mart(store.inputs.root)
                server_epoch = mart.digest if mart is not None else None
            else:
                require_mart(store.inputs.root)
        verdict = _check_epoch(path, request_selection, server_epoch)
    except (ValueError, OSError, *_UNEXPECTED_API_ERRORS) as exc:
        respond_error(handler, exc)
        return None
    if verdict.error is not None:
        respond_error(handler, ScreenerError(verdict.error))
        return None
    if not verdict.valid:
        handler.send_json(
            409,
            {"error": "dataset_epoch mismatch", "server_epoch": verdict.server_epoch},
        )
        return None
    return {key: value for key, value in request_selection.items() if key != "dataset_epoch"}


def handle_post_proof(path: str, selection: Any, store: Any, handler: Any) -> bool:
    """Dispatch a proof POST; response serialization stays in `respond`."""
    if path not in PROOF_POST_ROUTES:
        return False
    selection = _validated_selection(path, selection, store, handler)
    if selection is None:
        return True
    diagnostics = selection.get("include_plateau") is True
    selection = {key: value for key, value in selection.items() if key != "include_plateau"}
    stream = handler.headers.get("X-Progress-Stream") == "1"
    check_connected = handler.check_connected

    def respond_run(action: Callable[[Callable[[dict[str, Any]], None] | None], Any]) -> None:
        respond(handler, action, stream=stream)

    if path == "/api/proof/context":
        respond(handler, lambda _progress: window_context(store.proof, selection))
    elif path in {"/api/proof/windows", "/api/proof/plateau"}:
        profile = _profile_reader(path, selection)
        _guarded_run(
            store,
            store.proof_windows_lock if profile.windows else store.proof_profile_lock,
            profile.reader,
            profile.endpoint,
            profile.selection,
            check_connected,
            respond_run,
        )
    elif path == "/api/proof/optimize":
        with acquire_request_lock(store.proof_search_lock) as acquired:
            if not acquired:
                handler.send_json(
                    409,
                    {
                        "error": "Предыдущий подбор ещё выполняется. Повторите через несколько секунд."
                    },
                )
                return True
            respond_run(
                lambda on_progress: _search_run(store, selection, check_connected, on_progress)
            )
    else:
        respond_run(
            lambda on_progress: execute_cached_encoded(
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
                    on_progress=on_progress,
                ),
                check_connected,
                cache_enabled=not diagnostics,
            )
        )
    return True
