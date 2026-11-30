"""Mart-backed proof requests must not rediscover source or data trees."""

from __future__ import annotations

import json
import os
import sys
import threading
from http.client import HTTPConnection
from pathlib import Path
from typing import Any

import pytest

from moex_spread_lab.accounting.position_sizing import AUTO_SIZING
from moex_spread_lab.data.lake.legacy_series import LegacyJsonBarStore
from moex_spread_lab.data.lake.refresh_publication import publish_mart
from moex_spread_lab.strategies.pair_screener import ScreenerInputs
from moex_spread_lab.web.server import LoopbackHTTPServer, ScreenerStore, make_handler

_REPO = Path(__file__).resolve().parents[3]


def _start_server(store: ScreenerStore) -> tuple[LoopbackHTTPServer, threading.Thread]:
    server = LoopbackHTTPServer(("127.0.0.1", 0), make_handler(store))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


def _assert_payload(route: str, payload: dict[str, Any]) -> None:
    if route == "/api/bootstrap":
        assert payload["dataset_epoch"] == payload["catalog"]["dataset_epoch"]
        assert payload["strategies"]["strategies"]
        assert payload["coverage"]["pairs_total"] > 0


def _prepare_http_store(root: Path, monkeypatch: pytest.MonkeyPatch) -> ScreenerStore:
    for path in (_REPO / "packages/proof/tests", _REPO / "tests"):
        if str(path) not in sys.path:
            monkeypatch.syspath_prepend(str(path))
    from test_mart_proof_parity import _prepare_mart_eligible_workspace, _unlink_legacy_sources

    monkeypatch.setenv("MOEX_OFFLINE_ONLY", "1")
    _prepare_mart_eligible_workspace(root)
    publish_mart(root)
    _unlink_legacy_sources(root)
    return ScreenerStore(ScreenerInputs(root))


def test_mart_proof_http_requests_do_not_walk_trees(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _prepare_http_store(tmp_path, monkeypatch)
    from perf_equivalence_fixtures import pair_screen_request

    server, thread = _start_server(store)
    prohibited = (tmp_path / "data", tmp_path / "data-lake", _REPO / "src", _REPO / "packages")
    seen: list[tuple[str, str]] = []
    real_walk, real_scandir, real_rglob = os.walk, os.scandir, Path.rglob

    def record(kind: str, value: Any) -> None:
        if isinstance(value, (str, bytes, os.PathLike)):
            path = Path(os.fsdecode(value)).absolute()
            if any(path == base or path.is_relative_to(base) for base in prohibited):
                seen.append((kind, str(path)))

    def walk(path: Any, *args: Any, **kwargs: Any) -> Any:
        record("walk", path)
        return real_walk(path, *args, **kwargs)

    def scandir(path: Any = ".") -> Any:
        record("scandir", path)
        return real_scandir(path)

    def rglob(path: Path, pattern: str, *args: Any, **kwargs: Any) -> Any:
        record("rglob", path)
        return real_rglob(path, pattern, *args, **kwargs)

    pair = pair_screen_request()
    plateau = {
        "targets": [{"universe": "pair_screen", "pair": "CNYRUBF/CRZ6"}],
        "strategy": "mean_reversion",
        "fill": "next_open",
        "parameters": {"lookback": 12, "entry_z": 1.5, "exit_z": 0.4},
        "sizing": AUTO_SIZING,
    }
    requests = (
        ("GET", "/api/bootstrap", None),
        ("POST", "/api/proof/run", pair),
        ("GET", "/api/proof/catalog", None),
        ("POST", "/api/proof/windows", {"requests": [pair]}),
        ("POST", "/api/proof/plateau", plateau),
        ("POST", "/api/proof/plateau", {**pair, "scope": "single"}),
    )
    try:
        with monkeypatch.context() as guarded:
            guarded.setattr(os, "walk", walk)
            guarded.setattr(os, "scandir", scandir)
            guarded.setattr(Path, "rglob", rglob)
            guarded.setattr(
                LegacyJsonBarStore,
                "read",
                lambda *_args, **_kwargs: pytest.fail("legacy JSON read"),
            )
            for _ in range(2):
                for method, route, body in requests:
                    seen.clear()
                    conn = HTTPConnection("127.0.0.1", server.server_port, timeout=30)
                    try:
                        conn.request(
                            method,
                            route,
                            body=json.dumps(body) if body is not None else None,
                            headers={"Content-Type": "application/json"}
                            if body is not None
                            else {},
                        )
                        response = conn.getresponse()
                        payload = json.loads(response.read())
                        assert response.status == 200, (route, payload)
                        _assert_payload(route, payload)
                        assert not seen, (route, seen)
                    finally:
                        conn.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
        store.close()


def test_client_epoch_is_checked_against_the_verified_mart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for path in (_REPO / "packages/proof/tests", _REPO / "tests"):
        if str(path) not in sys.path:
            monkeypatch.syspath_prepend(str(path))
    from perf_equivalence_fixtures import pair_screen_request
    from test_mart_proof_parity import _prepare_mart_eligible_workspace

    monkeypatch.setenv("MOEX_OFFLINE_ONLY", "1")
    _prepare_mart_eligible_workspace(tmp_path)
    mart = publish_mart(tmp_path)
    store = ScreenerStore(ScreenerInputs(tmp_path))
    server, thread = _start_server(store)
    try:
        for epoch, expected in ((mart["mart_sha256"], 200), ("0" * 64, 409), (None, 409)):
            conn = HTTPConnection("127.0.0.1", server.server_port, timeout=30)
            request = {**pair_screen_request(), "dataset_epoch": epoch}
            try:
                conn.request(
                    "POST",
                    "/api/proof/run",
                    body=json.dumps(request),
                    headers={"Content-Type": "application/json"},
                )
                response = conn.getresponse()
                payload = json.loads(response.read())
                assert response.status == expected, payload
                if expected == 409:
                    assert payload == {
                        "error": "dataset_epoch mismatch",
                        "server_epoch": mart["mart_sha256"],
                    }
                else:
                    assert payload["run_id"]
            finally:
                conn.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
        store.close()


def test_proof_routes_reject_missing_mart_without_initializing_proof(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MOEX_OFFLINE_ONLY", "1")
    store = ScreenerStore(ScreenerInputs(tmp_path))
    server, thread = _start_server(store)
    try:
        for method, route in (
            ("GET", "/api/bootstrap"),
            ("GET", "/api/proof/catalog"),
            ("GET", "/api/proof/coverage"),
            ("POST", "/api/proof/run"),
            ("POST", "/api/proof/optimize"),
            ("POST", "/api/proof/windows"),
            ("POST", "/api/proof/plateau"),
        ):
            conn = HTTPConnection("127.0.0.1", server.server_port, timeout=30)
            try:
                conn.request(
                    method,
                    route,
                    body="{}" if method == "POST" else None,
                    headers={"Content-Type": "application/json"} if method == "POST" else {},
                )
                response = conn.getresponse()
                payload = json.loads(response.read())
                assert response.status == 400, (route, payload)
                assert "Data Mart" in payload["error"]
                assert store._proof is None
            finally:
                conn.close()
        conn = HTTPConnection("127.0.0.1", server.server_port, timeout=30)
        try:
            conn.request(
                "POST",
                "/api/dev/probe",
                body=json.dumps({"action": "catalog"}),
                headers={"Content-Type": "application/json"},
            )
            response = conn.getresponse()
            assert response.status == 400
            assert "Data Mart" in json.loads(response.read())["error"]
            assert store._proof is None
        finally:
            conn.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
        store.close()


def test_stream_publishes_primary_before_plateau_with_the_same_run_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mart_http_fixtures import publish_fixture_mart
    from moex_spread_lab.proof import proof_search
    from proof_fixtures import PAIR, two_calendar_windows

    monkeypatch.setenv("MOEX_OFFLINE_ONLY", "1")
    two_calendar_windows(tmp_path)
    publish_fixture_mart(tmp_path)
    entered, release = threading.Event(), threading.Event()
    original = proof_search._plateau

    def hold(case: Any, progress: Any) -> Any:
        entered.set()
        assert release.wait(20)
        return original(case, progress)

    monkeypatch.setattr(proof_search, "_plateau", hold)
    store = ScreenerStore(ScreenerInputs(tmp_path))
    server, thread = _start_server(store)
    conn = HTTPConnection("127.0.0.1", server.server_port, timeout=30)
    try:
        conn.request(
            "POST",
            "/api/proof/run",
            body=json.dumps({**PAIR, "include_plateau": True}),
            headers={"Content-Type": "application/json", "X-Progress-Stream": "1"},
        )
        response = conn.getresponse()
        assert response.status == 200
        frames = []
        while not any(frame["type"] == "primary" for frame in frames):
            frames.append(json.loads(response.readline()))
        assert entered.wait(10)
        primary = frames[-1]["data"]
        assert "plateau" not in primary
        release.set()
        frames.extend(json.loads(line) for line in response.read().splitlines())
        final = frames[-1]["data"]
        assert frames[-1]["type"] == "result"
        assert final["run_id"] == primary["run_id"]
        assert {key: value for key, value in final.items() if key != "plateau"} == primary
        assert "fields" in final["plateau"]
    finally:
        release.set()
        conn.close()
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
        store.close()
