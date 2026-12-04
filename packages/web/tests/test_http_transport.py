"""WP1 (#396) transport, lock-free static/health dispatch, and daemon restart tests."""

from __future__ import annotations

import errno
import gzip
import json
import re
import signal
import socket
import sys
import tempfile
import threading
import time
import unittest
from http.client import HTTPConnection
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar, cast
from unittest import mock

_REPO_ROOT = Path(__file__).resolve().parents[3]
for _extra in (_REPO_ROOT / "packages/proof/tests", _REPO_ROOT / "tests"):
    if str(_extra) not in sys.path:
        sys.path.insert(0, str(_extra))

import moex_spread_lab.web.http_handler as http_handler  # noqa: E402
import moex_spread_lab.web.server as web_server  # noqa: E402
from moex_spread_lab.data.lake.refresh_publication import dataset_lock  # noqa: E402
from moex_spread_lab.strategies.pair_screener import ScreenerInputs  # noqa: E402
from proof_fixtures import two_calendar_windows  # noqa: E402


class DrainBodyFramingTests(unittest.TestCase):
    """An undrained request body must close the connection, not poison keep-alive (#483)."""

    @staticmethod
    def _drain(size: int, body: bytes) -> tuple[bool, bytes]:
        handler = SimpleNamespace(rfile=BytesIO(body), close_connection=False)
        http_handler.LoopbackHandler.drain_body(cast(Any, handler), size)
        return handler.close_connection, handler.rfile.read()

    def test_fully_drained_body_keeps_the_connection(self) -> None:
        self.assertEqual(self._drain(7, b"payload"), (False, b""))
        self.assertEqual(self._drain(0, b""), (False, b""))

    def test_body_past_the_drain_cap_closes_the_connection(self) -> None:
        closed, rest = self._drain(64 * 1024 * 1024 + 1, b"x" * 10)
        self.assertTrue(closed)
        self.assertEqual(rest, b"")

    def test_short_or_negative_body_closes_the_connection(self) -> None:
        self.assertTrue(self._drain(10, b"abc")[0])
        self.assertTrue(self._drain(-1, b"abc")[0])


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
        from mart_http_fixtures import publish_fixture_mart

        publish_fixture_mart(cls.root)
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

    def test_http11_keep_alive_reuses_single_tcp_connection_across_requests(self) -> None:
        conn = HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request("GET", "/")
            r1 = conn.getresponse()
            self.assertEqual(r1.version, 11)
            self.assertEqual(r1.status, 200)
            etag = r1.getheader("ETag")
            self.assertIsNotNone(etag)
            self.assertEqual(r1.getheader("Cache-Control"), "no-cache")
            r1.read()
            assert conn.sock is not None
            first_peer = conn.sock.getsockname()

            conn.request("GET", "/", headers={"If-None-Match": str(etag)})
            r2 = conn.getresponse()
            self.assertEqual(r2.status, 304)
            self.assertEqual(r2.read(), b"")
            assert conn.sock is not None
            self.assertEqual(conn.sock.getsockname(), first_peer)

            conn.request("GET", "/api/strategies", headers={"Accept-Encoding": "gzip"})
            r3 = conn.getresponse()
            self.assertEqual(r3.status, 200)
            self.assertEqual(r3.getheader("Content-Encoding"), "gzip")
            self.assertEqual(r3.getheader("Cache-Control"), "no-store")
            decompressed = gzip.decompress(r3.read())
            self.assertEqual(json.loads(decompressed)["schema_version"], "strategy-registry.v1")
            assert conn.sock is not None
            self.assertEqual(conn.sock.getsockname(), first_peer)

            conn.request("GET", "/api/timeframes", headers={"Accept-Encoding": "gzip"})
            r4 = conn.getresponse()
            self.assertEqual(r4.status, 200)
            self.assertIsNone(r4.getheader("Content-Encoding"))
            self.assertIsInstance(json.loads(r4.read()), list)
            assert conn.sock is not None
            self.assertEqual(conn.sock.getsockname(), first_peer)
        finally:
            conn.close()

    def test_static_etag_conditional_matching_and_file_change_invalidation(self) -> None:
        status, headers, raw = self._get("/static/css/layout.css")
        self.assertEqual(status, 200)
        etag = headers["etag"]
        self.assertEqual(headers["cache-control"], "no-cache")
        self.assertGreater(len(raw), 100)

        for match_hdr in (etag, f"W/{etag}", f'"other", {etag}', "*"):
            st, hdrs, body = self._get("/static/css/layout.css", {"If-None-Match": match_hdr})
            self.assertEqual(st, 304, match_hdr)
            self.assertEqual(hdrs["etag"], etag)
            self.assertEqual(body, b"")

        st_miss, _, body_miss = self._get("/static/css/layout.css", {"If-None-Match": '"stale"'})
        self.assertEqual(st_miss, 200)
        self.assertEqual(body_miss, raw)

        with tempfile.TemporaryDirectory() as tmp:
            asset = Path(tmp) / "sample.js"
            asset.write_text("export const v = 1;\n", encoding="utf-8")
            b1, e1 = http_handler._load_static_entry(asset)
            time.sleep(0.005)
            asset.write_text("export const v = 22;\n", encoding="utf-8")
            b2, e2 = http_handler._load_static_entry(asset)
            self.assertNotEqual(b1, b2)
            self.assertNotEqual(e1, e2)

    def test_json_gzip_honors_qvalues_and_preserves_payload_parity(self) -> None:
        st_plain, hdrs_plain, raw_plain = self._get("/api/proof/catalog")
        self.assertEqual(st_plain, 200)
        self.assertNotIn("content-encoding", hdrs_plain)

        st_q0, hdrs_q0, raw_q0 = self._get(
            "/api/proof/catalog", {"Accept-Encoding": "gzip;q=0, identity;q=1"}
        )
        self.assertEqual(st_q0, 200)
        self.assertNotIn("content-encoding", hdrs_q0)
        self.assertEqual(raw_q0, raw_plain)

        st_gz, hdrs_gz, raw_gz = self._get(
            "/api/proof/catalog", {"Accept-Encoding": "deflate, gzip;q=0.9"}
        )
        self.assertEqual(st_gz, 200)
        self.assertEqual(hdrs_gz["content-encoding"], "gzip")
        self.assertEqual(hdrs_gz["vary"], "Accept-Encoding")
        self.assertLess(len(raw_gz), len(raw_plain))
        self.assertEqual(gzip.decompress(raw_gz), raw_plain)

    def test_http11_ndjson_stream_emits_connection_close(self) -> None:
        conn = HTTPConnection("127.0.0.1", self.port, timeout=15)
        try:
            body = json.dumps(
                {"universe": "pair_screen", "pair": "CNYRUBF/CRZ6", "strategy": "mean_reversion"}
            ).encode("utf-8")
            conn.request(
                "POST",
                "/api/proof/run",
                body=body,
                headers={"Content-Type": "application/json", "X-Progress-Stream": "1"},
            )
            resp = conn.getresponse()
            self.assertEqual(resp.version, 11)
            self.assertEqual(resp.status, 200)
            self.assertEqual(resp.getheader("Connection"), "close")
            lines = [json.loads(line) for line in resp.read().decode("utf-8").splitlines() if line]
            self.assertEqual(lines[-1]["type"], "result")
        finally:
            conn.close()

    def test_index_html_modulepreloads_every_static_js_module(self) -> None:
        status, _, raw = self._get("/")
        self.assertEqual(status, 200)
        html = raw.decode("utf-8")
        preloaded = set(
            re.findall(r'<link\s+rel="modulepreload"\s+href="/static/js/([^"]+)"\s*>', html)
        )
        expected = {path.name for path in (http_handler.STATIC_DIR / "js").glob("*.js")}
        self.assertEqual(preloaded, expected)


if __name__ == "__main__":
    unittest.main()
