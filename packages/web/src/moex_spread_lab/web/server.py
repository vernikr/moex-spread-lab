"""Loopback-only HTTP server and the thread-safe local research store.

`ScreenerStore` caches the shared `ProofService`; `serve` binds the request
handler to one store and answers GET/POST dispatch. Loopback discovery goes
through the `/api/dev/health` endpoint.
"""

from __future__ import annotations

import errno
import json
import signal
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from moex_spread_lab.core._fastcore_loader import clean_obj
from moex_spread_lab.core.code_digest import math_code_digest
from moex_spread_lab.core.constants import WORKSTATION_PORT
from moex_spread_lab.data.lake.refresh_publication import dataset_lock
from moex_spread_lab.proof.cache.execution import runtime_signature
from moex_spread_lab.proof.catalog_store import discover_proof_plugins
from moex_spread_lab.proof.proof_pool import get_worker_pool
from moex_spread_lab.proof.service import ProofService
from moex_spread_lab.strategies import pair_screener as _pair_screener

from .dispatch import dispatch_get, dispatch_post, split_path
from .http_handler import INDEX_PAGES, VENDOR_URL_PATH, LoopbackHandler

_STDLIB_HTTP_SERVER = ThreadingHTTPServer


class LoopbackHTTPServer(ThreadingHTTPServer):
    """Loopback server with daemon request threads and bounded restart bind retry."""

    allow_reuse_address = True
    daemon_threads = True
    bind_retry_attempts = 20
    bind_retry_delay_s = 0.05

    def server_bind(self) -> None:
        port = self.server_address[1] if len(self.server_address) > 1 else 0
        attempts = self.bind_retry_attempts if port != 0 else 1
        for attempt in range(attempts):
            try:
                super().server_bind()
                return
            except OSError as exc:
                if exc.errno != errno.EADDRINUSE or attempt + 1 >= attempts:
                    raise
                time.sleep(self.bind_retry_delay_s)


def _is_lockless_get(path: str) -> bool:
    return (
        path == "/api/dev/health"
        or path in INDEX_PAGES
        or path in {"/favicon.ico", VENDOR_URL_PATH}
        or path.startswith("/static/")
    )


@contextmanager
def sigterm_interrupt() -> Iterator[None]:
    """Turn SIGTERM into ``KeyboardInterrupt`` on the main thread, restoring the old handler."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return

    def _terminate(_signum: int, _frame: Any) -> None:
        raise KeyboardInterrupt

    previous = signal.signal(signal.SIGTERM, _terminate)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, previous)


class ScreenerStore:
    def __init__(self, inputs: _pair_screener.ScreenerInputs):
        math_code_digest()
        runtime_signature()
        for timeframe in ("1d", "1h"):
            discover_proof_plugins(timeframe)
        self.inputs = inputs
        self.settings_and_search_history_lock = threading.Lock()
        self.refresh_lock = threading.Lock()
        self.proof_search_lock = threading.Lock()
        self.proof_profile_lock = threading.Lock()
        self.proof_windows_lock = threading.Lock()
        self._calendar: Any = None
        self._proof: ProofService | None = None
        # `ThreadingHTTPServer` serves first requests concurrently; an unsynchronized lazy
        # `ProofService` would be built twice and the orphaned worker pool never closed.
        self._proof_lock = threading.Lock()
        self._run_id_index: dict[Path, tuple[tuple[int, int, int] | None, set[str]]] = {}

    @property
    def proof(self) -> ProofService:
        with self._proof_lock:
            if self._proof is None:
                self._proof = ProofService(
                    self.inputs.root,
                    calendar=self._calendar,
                    pool_factory=get_worker_pool,
                )
            return self._proof

    @property
    def calendar(self) -> Any:
        with self._proof_lock:
            if self._calendar is None:
                self._calendar = self.proof.calendar_data
            return self._calendar

    def close(self) -> None:
        with self._proof_lock:
            proof = self._proof
            self._proof = None
        if proof is not None:
            proof.close()

    @staticmethod
    def _run_ids(path: Path) -> set[str]:
        """Every recorded ``run_id``; a torn tail must not hide an earlier duplicate.

        Read in binary and decode per line with ``errors="replace"``: an interrupted write can
        leave a half-written UTF-8 sequence, and one such byte must not fail every later save.
        """
        try:
            raw = path.read_bytes()
        except FileNotFoundError:
            return set()
        ids: set[str] = set()
        for line in raw.splitlines():
            try:
                record = json.loads(line.decode("utf-8", errors="replace"))
            except ValueError:
                continue
            if isinstance(record, dict) and isinstance(record.get("run_id"), str):
                ids.add(record["run_id"])
        return ids

    @staticmethod
    def _file_identity(path: Path) -> tuple[int, int, int] | None:
        try:
            st = path.stat()
        except FileNotFoundError:
            return None
        return st.st_size, st.st_mtime_ns, st.st_ino

    def _known_run_ids(self, path: Path) -> set[str]:
        """Recorded ids, re-parsed only when the file changed outside this store (#485)."""
        identity = self._file_identity(path)
        cached = self._run_id_index.get(path)
        if cached is None or cached[0] != identity:
            cached = (identity, self._run_ids(path))
            self._run_id_index[path] = cached
        return cached[1]

    def _save(self, path: Path, result: dict[str, Any]) -> None:
        with self.settings_and_search_history_lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            known = self._known_run_ids(path)
            if result["run_id"] in known:
                return
            record = clean_obj({**result, "recorded_at": datetime.now(UTC).isoformat()})
            line = json.dumps(record, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            prefix = b""
            if path.exists() and path.stat().st_size:
                with path.open("rb") as handle:
                    handle.seek(-1, 2)
                    if handle.read(1) != b"\n":
                        prefix = b"\n"
            with path.open("ab") as handle:
                handle.write(prefix + line.encode("utf-8") + b"\n")
            known.add(result["run_id"])
            self._run_id_index[path] = (self._file_identity(path), known)

    def save_proof_search(self, result: dict[str, Any]) -> None:
        self._save(self.inputs.root / "data/analytics/proof-searches.jsonl", result)


def _authorize(
    handler: Any, path: str, *, denial_message: str, close_on_denial: bool = False
) -> bool:
    allowed = not (
        (path.startswith("/api/dev/") and not handler.local_dev_request())
        or not handler.local_request()
        or not handler.local_origin()
    )
    if allowed:
        return True
    if close_on_denial:
        handler.close_connection = True
    handler.send_json(403, {"error": denial_message})
    return False


def make_handler(store: ScreenerStore) -> type[BaseHTTPRequestHandler]:
    """Bind one request handler class to the loopback store."""

    class Handler(LoopbackHandler):
        def do_GET(self) -> None:
            path = split_path(self.path)
            if not _authorize(self, path, denial_message="local host only"):
                return
            if _is_lockless_get(path):
                dispatch_get(self, store, path)
                return
            with dataset_lock(store.inputs.root):
                dispatch_get(self, store, path)

        def do_POST(self) -> None:
            path = split_path(self.path)
            if not _authorize(
                self,
                path,
                denial_message="local origin only",
                close_on_denial=True,
            ):
                return
            if path == "/api/data/refresh":
                dispatch_post(self, store, path)
            else:
                with dataset_lock(store.inputs.root):
                    dispatch_post(self, store, path)

    return Handler


def serve(
    inputs: _pair_screener.ScreenerInputs, port: int = WORKSTATION_PORT, host: str = "127.0.0.1"
) -> None:
    if not 0 <= port <= 65535:
        raise _pair_screener.ScreenerError("порт должен быть в диапазоне 0–65535")
    if host not in {"127.0.0.1", "0.0.0.0"}:
        raise _pair_screener.ScreenerError("host должен быть 127.0.0.1 или 0.0.0.0")
    store = ScreenerStore(inputs)
    server_cls = (
        LoopbackHTTPServer if ThreadingHTTPServer is _STDLIB_HTTP_SERVER else ThreadingHTTPServer
    )
    server = server_cls((host, port), make_handler(store))
    try:
        with sigterm_interrupt():
            shown = "127.0.0.1" if host == "0.0.0.0" else host
            scope = " (listening on all interfaces)" if host == "0.0.0.0" else ""
            print(
                f"Local research screener: http://{shown}:{server.server_port}{scope}", flush=True
            )
            server.serve_forever()
    finally:
        server.server_close()
        store.close()
