"""Base HTTP handler shared by every route module.

Owns response framing (headers, `no-store`, CSP), NDJSON progress streaming, the
loopback-only host/origin guard, static asset resolution, and client-cancellation
detection; route modules decide *what* to answer.
"""

from __future__ import annotations

import ipaddress
import json
import os
import select
import socket
from contextlib import suppress
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from moex_spread_lab.core._fastcore_loader import clean_obj

WEB_PACKAGE_DIR = Path(__file__).resolve().parent
STATIC_DIR = (WEB_PACKAGE_DIR / "static").resolve()
VENDOR_DIR = (WEB_PACKAGE_DIR / "vendor").resolve()

CSP_HEADER = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self' 'unsafe-inline'; "
    "connect-src 'self'; "
    "object-src 'none'; "
    "frame-ancestors 'none'"
)

STATIC_MIME_TYPES: dict[str, str] = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
}

INDEX_PAGES = frozenset({"/", "/proof"})
VENDOR_URL_PATH = "/vendor/lightweight-charts.standalone.production.js"


def _header_token(value: str | None) -> str:
    return (value or "").strip().lower()


def _allowed_hosts_env() -> set[str]:
    return {
        _header_token(p) for p in os.environ.get("MSL_ALLOWED_HOSTS", "").split(",") if p.strip()
    }


def _json_bytes(value: Any) -> bytes:
    return json.dumps(clean_obj(value), ensure_ascii=False, allow_nan=False).encode("utf-8")


def resolve_static_asset(url_path: str) -> tuple[Path, str] | None:
    """Map `/static/<rel>` to a file inside `static/`; anything else resolves to `None`."""
    rel = unquote(url_path.removeprefix("/static/"))
    if not rel or "\x00" in rel or rel.startswith("/"):
        return None
    try:
        candidate = (STATIC_DIR / rel).resolve()
    except (OSError, ValueError):
        return None
    if not candidate.is_relative_to(STATIC_DIR) or not candidate.is_file():
        return None
    mime = STATIC_MIME_TYPES.get(candidate.suffix)
    if mime is None:
        return None
    return candidate, mime


def vendor_asset() -> Path:
    """The vendored charting bundle served outside `/static/`."""
    return VENDOR_DIR / "lightweight-charts.standalone.production.js"


class LoopbackHandler(BaseHTTPRequestHandler):
    """One request-scoped handler: framing helpers plus loopback-only guards."""

    def send_asset(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", CSP_HEADER)
        self.end_headers()
        # The browser may supersede this run with a newer selection mid-write.
        with suppress(BrokenPipeError, ConnectionResetError):
            self.wfile.write(body)

    def drain_body(self, size: int) -> None:
        """Consume an unread request body so loopback clients see the status, not a reset.

        Kernels RST sockets closed with unread received data (most visible on macOS).
        """
        remaining = max(0, min(size, 64 * 1024 * 1024))
        while remaining > 0:
            chunk = self.rfile.read(min(65536, remaining))
            if not chunk:
                break
            remaining -= len(chunk)

    def send_json(self, status: int, value: Any) -> None:
        self.send_asset(status, _json_bytes(value), "application/json; charset=utf-8")

    def start_ndjson(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", CSP_HEADER)
        self.close_connection = True
        self.end_headers()

    def emit_ndjson(self, value: Any) -> None:
        line = _json_bytes(value) + b"\n"
        try:
            self.wfile.write(line)
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError) as exc:
            raise ConnectionAbortedError("Клиент закрыл соединение.") from exc

    def server_port(self) -> int:
        """The bound loopback port; `BaseServer` does not declare it."""
        return getattr(self.server, "server_port", 0)

    def local_peer(self) -> bool:
        """Whether the TCP peer is loopback, not merely a client-chosen `Host` header."""
        peer = self.client_address[0]
        if peer in {"127.0.0.1", "::1"}:
            return True
        try:
            return ipaddress.ip_address(peer).is_loopback
        except ValueError:
            return False

    def loopback_host(self) -> bool:
        port = self.server_port()
        return _header_token(self.headers.get("Host")) in {f"127.0.0.1:{port}", f"localhost:{port}"}

    def local_request(self) -> bool:
        """Loopback by default; `MSL_ALLOWED_HOSTS` is an explicit preview/proxy opt-in only.

        A loopback `Host` is client-controlled, so it is admitted only from a loopback peer: a
        server bound to `0.0.0.0` would otherwise serve its whole API to anyone sending
        `Host: 127.0.0.1:<port>`. A preview host is reached *through* a proxy, so its admission
        rests on the exact `MSL_ALLOWED_HOSTS` name instead of the peer address.
        """
        extra = _allowed_hosts_env()
        if "*" in extra or _header_token(self.headers.get("Host")) in extra:
            return True
        return self.loopback_host() and self.local_peer()

    def local_origin(self) -> bool:
        origin = self.headers.get("Origin")
        if origin is None:
            return True
        port = self.server_port()
        extra = _allowed_hosts_env()
        if "*" in extra:
            return True
        allowed = {f"http://127.0.0.1:{port}", f"http://localhost:{port}"}
        # A preview host may be reached over plain http (local debug proxy, tunnel without TLS),
        # and `local_request` accepts its `Host` regardless of scheme, so the scheme must not be
        # the thing that turns every POST into a 403.
        allowed |= {f"http://{host}" for host in extra} | {f"https://{host}" for host in extra}
        return _header_token(origin) in allowed

    def local_dev_request(self) -> bool:
        """Development endpoints never inherit preview-host opt-ins."""
        port = self.server_port()
        origin = self.headers.get("Origin")
        return (
            self.local_peer()
            and self.loopback_host()
            and (
                origin is None
                or _header_token(origin) in {f"http://127.0.0.1:{port}", f"http://localhost:{port}"}
            )
        )

    def check_connected(self) -> None:
        """Abort an expensive replay after its browser fetch has been cancelled."""
        if select.select([self.connection], [], [], 0)[0] and not self.connection.recv(
            1, socket.MSG_PEEK
        ):
            raise ConnectionAbortedError("Клиент отменил подбор.")

    def serve_static(self, path: str) -> bool:
        """Answer index/vendor/`/static/` GETs; `False` means "not a static path"."""
        if path == "/favicon.ico":
            self.send_response(204)
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", CSP_HEADER)
            self.end_headers()
            return True
        if path in INDEX_PAGES:
            target, mime = STATIC_DIR / "index.html", "text/html; charset=utf-8"
        elif path == VENDOR_URL_PATH:
            target, mime = vendor_asset(), "application/javascript; charset=utf-8"
        elif path.startswith("/static/"):
            resolved = resolve_static_asset(path)
            if resolved is None:
                self.send_json(404, {"error": "not found"})
                return True
            target, mime = resolved
        else:
            return False
        try:
            self.send_asset(200, target.read_bytes(), mime)
        except OSError:
            self.send_json(404, {"error": "not found"})
        return True

    def log_message(self, format: str, *args: Any) -> None:
        """Silence per-request stderr logging: the CLI prints its own status lines."""
        del format, args
