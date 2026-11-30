"""WP1 (#396) transport, lock-free static/health dispatch, and daemon restart tests."""

from __future__ import annotations

import errno
import json
import signal
import socket
import sys
import tempfile
import threading
import time
import unittest
from http.client import HTTPConnection
from pathlib import Path
from typing import ClassVar
from unittest import mock

_REPO_ROOT = Path(__file__).resolve().parents[3]
for _extra in (_REPO_ROOT / "packages/proof/tests", _REPO_ROOT / "tests"):
    if str(_extra) not in sys.path:
        sys.path.insert(0, str(_extra))

import moex_spread_lab.web.server as web_server  # noqa: E402
from moex_spread_lab.data.lake.refresh_publication import dataset_lock  # noqa: E402
from moex_spread_lab.strategies.pair_screener import ScreenerInputs  # noqa: E402
from proof_fixtures import two_calendar_windows  # noqa: E402


class LoopbackServerLifecycleTests(unittest.TestCase):
    def test_loopback_server_enables_reuse_address_and_daemon_threads(self) -> None:
        self.assertTrue(web_server.LoopbackHTTPServer.allow_reuse_address)
        self.assertTrue(web_server.LoopbackHTTPServer.daemon_threads)

    def test_server_bind_retries_transient_eaddrinuse_then_succeeds(self) -> None:
        attempts = 0
        original_bind = web_server.ThreadingHTTPServer.server_bind

        def flaky_bind(srv: web_server.ThreadingHTTPServer) -> None:
            nonlocal attempts
            attempts += 1
            if attempts < 3:
                raise OSError(errno.EADDRINUSE, "Address already in use")
            original_bind(srv)

        store = web_server.ScreenerStore(ScreenerInputs(Path.cwd()))
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]

        with (
            mock.patch.object(web_server.ThreadingHTTPServer, "server_bind", flaky_bind),
            mock.patch.object(web_server.LoopbackHTTPServer, "bind_retry_delay_s", 0.001),
        ):
            srv = web_server.LoopbackHTTPServer(("127.0.0.1", port), web_server.make_handler(store))
            try:
                self.assertEqual(srv.server_port, port)
                self.assertEqual(attempts, 3)
            finally:
                srv.server_close()
                store.close()

    def test_server_bind_raises_when_port_stays_occupied(self) -> None:
        store = web_server.ScreenerStore(ScreenerInputs(Path.cwd()))
        blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        blocker.bind(("127.0.0.1", 0))
        blocker.listen(1)
        port = blocker.getsockname()[1]
        try:
            with (
                mock.patch.object(web_server.LoopbackHTTPServer, "bind_retry_attempts", 2),
                mock.patch.object(web_server.LoopbackHTTPServer, "bind_retry_delay_s", 0.001),
                self.assertRaises(OSError) as ctx,
            ):
                web_server.LoopbackHTTPServer(("127.0.0.1", port), web_server.make_handler(store))
            self.assertEqual(ctx.exception.errno, errno.EADDRINUSE)
        finally:
            blocker.close()
            store.close()

    def test_serve_releases_socket_cleanly_on_sigterm_and_allows_immediate_rebind(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
                probe.bind(("127.0.0.1", 0))
                port = probe.getsockname()[1]

            old_handler = signal.getsignal(signal.SIGTERM)

            def trigger_sigterm() -> None:
                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline:
                    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as check:
                        if check.connect_ex(("127.0.0.1", port)) == 0:
                            signal.raise_signal(signal.SIGTERM)
                            return
                    time.sleep(0.01)

            killer = threading.Thread(target=trigger_sigterm, daemon=True)
            killer.start()
            with self.assertRaises(KeyboardInterrupt):
                web_server.serve(ScreenerInputs(root), port=port, host="127.0.0.1")
            killer.join(timeout=2)
            self.assertEqual(signal.getsignal(signal.SIGTERM), old_handler)

            store = web_server.ScreenerStore(ScreenerInputs(root))
            rebound = web_server.LoopbackHTTPServer(
                ("127.0.0.1", port), web_server.make_handler(store)
            )
            try:
                self.assertEqual(rebound.server_port, port)
            finally:
                rebound.server_close()
                store.close()


class LocklessStaticAndHealthDispatchTests(unittest.TestCase):
    _tmp: ClassVar[tempfile.TemporaryDirectory[str]]
    root: ClassVar[Path]
    store: ClassVar[web_server.ScreenerStore]
    server: ClassVar[web_server.LoopbackHTTPServer]
    port: ClassVar[int]

    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls._tmp.name)
        two_calendar_windows(cls.root)
        cls.store = web_server.ScreenerStore(ScreenerInputs(cls.root))
        cls.server = web_server.LoopbackHTTPServer(
            ("127.0.0.1", 0), web_server.make_handler(cls.store)
        )
        cls.port = cls.server.server_port
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        cls.store.close()
        cls._tmp.cleanup()

    def _get(
        self, path: str, headers: dict[str, str] | None = None
    ) -> tuple[int, dict[str, str], bytes]:
        conn = HTTPConnection("127.0.0.1", self.port, timeout=3)
        try:
            conn.request("GET", path, headers=headers or {})
            resp = conn.getresponse()
            raw = resp.read()
            return resp.status, {k.lower(): v for k, v in resp.getheaders()}, raw
        finally:
            conn.close()

    def test_static_favicon_and_health_never_acquire_dataset_lock(self) -> None:
        with mock.patch.object(
            web_server,
            "dataset_lock",
            side_effect=AssertionError("dataset_lock acquired on lockless route"),
        ):
            for route, expected_status in (
                ("/", 200),
                ("/proof", 200),
                ("/favicon.ico", 204),
                ("/static/css/layout.css", 200),
                ("/static/js/app.js", 200),
                ("/static/js/missing.js", 404),
                ("/static/../server.py", 404),
                ("/vendor/lightweight-charts.standalone.production.js", 200),
                ("/api/dev/health", 200),
            ):
                status, _, raw = self._get(route)
                self.assertEqual(status, expected_status, route)
                if route == "/api/dev/health":
                    self.assertEqual(json.loads(raw)["port"], self.port)

    def test_static_and_health_respond_while_exclusive_dataset_lock_is_held(self) -> None:
        with dataset_lock(self.root, exclusive=True):
            status_root, _, _ = self._get("/")
            status_health, _, _ = self._get("/api/dev/health")
            self.assertEqual(status_root, 200)
            self.assertEqual(status_health, 200)

    def test_api_reads_still_acquire_shared_dataset_lock(self) -> None:
        entered = 0
        real_lock = dataset_lock

        def counting_lock(root: Path, *, exclusive: bool = False):
            nonlocal entered
            entered += 1
            return real_lock(root, exclusive=exclusive)

        with mock.patch.object(web_server, "dataset_lock", side_effect=counting_lock):
            status, _, _ = self._get("/api/timeframes")
        self.assertEqual(status, 200)
        self.assertEqual(entered, 1)


if __name__ == "__main__":
    unittest.main()
