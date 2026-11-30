"""Real HTTP results survive restarts without recomputation or epoch mixing."""

import json
from http.client import HTTPConnection
from pathlib import Path
from typing import Any

import pytest

from moex_spread_lab.accounting.position_sizing import AUTO_SIZING
from moex_spread_lab.core.settings import save_settings
from moex_spread_lab.strategies.pair_screener import ScreenerInputs
from moex_spread_lab.web import routes_proof
from moex_spread_lab.web.server import ScreenerStore
from test_mart_no_walk import _prepare_http_store, _start_server


def _post(port: int, path: str, body: dict[str, Any]) -> dict[str, Any]:
    conn = HTTPConnection("127.0.0.1", port, timeout=60)
    try:
        conn.request("POST", path, json.dumps(body), {"Content-Type": "application/json"})
        response = conn.getresponse()
        result = json.loads(response.read())
        assert response.status == 200, result
        return result
    finally:
        conn.close()


def test_real_endpoint_results_cache_across_restart_and_invalidate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _prepare_http_store(tmp_path, monkeypatch)
    from perf_equivalence_fixtures import pair_screen_request

    pair = pair_screen_request()
    plateau = {
        "targets": [{"universe": "pair_screen", "pair": "CNYRUBF/CRZ6"}],
        "strategy": "mean_reversion",
        "fill": "next_open",
        "parameters": {"lookback": 12, "entry_z": 1.5, "exit_z": 0.4},
        "sizing": AUTO_SIZING,
    }
    cases = {
        "/api/proof/run": ("research_run", pair),
        "/api/proof/windows": ("window_summaries", {"requests": [pair]}),
        "/api/proof/plateau": ("checked_plateau", plateau),
    }
    counts: dict[str, int] = dict.fromkeys(cases, 0)
    for path, (name, _) in cases.items():
        original = getattr(routes_proof, name)

        def counted(*args: Any, _path: str = path, _read: Any = original, **kwargs: Any) -> Any:
            counts[_path] += 1
            return _read(*args, **kwargs)

        monkeypatch.setattr(routes_proof, name, counted)
    server, thread = _start_server(store)
    try:
        monkeypatch.setenv("MOEX_DERIVED_CACHE", "0")
        fresh = {path: _post(server.server_port, path, body) for path, (_, body) in cases.items()}
        monkeypatch.delenv("MOEX_DERIVED_CACHE")
        for path, (_, body) in cases.items():
            assert _post(server.server_port, path, body) == fresh[path]
            assert counts[path] == 2
            assert _post(server.server_port, path, body) == fresh[path]
            assert counts[path] == 2, (path, fresh[path])
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
        store.close()

    store = ScreenerStore(ScreenerInputs(tmp_path))
    server, thread = _start_server(store)
    try:
        for path, (_, body) in cases.items():
            assert _post(server.server_port, path, body) == fresh[path]
            assert counts[path] == 2
        save_settings(tmp_path, {"initial_capital_rub": 600000.0})
        _post(server.server_port, "/api/proof/run", pair)
        assert counts["/api/proof/run"] == 3
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
        store.close()


def test_published_ruonia_epoch_invalidates_real_http_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from moex_spread_lab.data.lake.refresh_publication import publish_mart

    repo = Path(__file__).resolve().parents[3]
    monkeypatch.syspath_prepend(str(repo / "tests"))
    monkeypatch.syspath_prepend(str(repo / "packages/proof/tests"))
    from perf_equivalence_fixtures import calendar_spread_request
    from test_mart_proof_parity import _prepare_mart_eligible_workspace

    monkeypatch.setenv("MOEX_OFFLINE_ONLY", "1")
    monkeypatch.delenv("MOEX_DERIVED_CACHE", raising=False)
    _prepare_mart_eligible_workspace(tmp_path)
    first = publish_mart(tmp_path)["mart_sha256"]
    store = ScreenerStore(ScreenerInputs(tmp_path))
    original = routes_proof.research_run
    calls: list[int] = []

    def counted(*args: Any, **kwargs: Any) -> Any:
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(routes_proof, "research_run", counted)
    server, thread = _start_server(store)
    try:
        request = calendar_spread_request()
        initial = _post(server.server_port, "/api/proof/run", request)
        assert _post(server.server_port, "/api/proof/run", request) == initial
        assert len(calls) == 1
        source = tmp_path / "data/benchmark-cache/CBR_RUONIA.json"
        text = source.read_text()
        assert "15.0" in text
        source.write_text(text.replace("15.0", "16.0"))
        assert _post(server.server_port, "/api/proof/run", request) == initial
        assert len(calls) == 1
        second = publish_mart(tmp_path)["mart_sha256"]
        assert first != second
        _post(server.server_port, "/api/proof/run", request)
        assert len(calls) == 2
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
        store.close()


def test_single_plateau_cache_equals_legacy_full_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _prepare_http_store(tmp_path, monkeypatch)
    from perf_equivalence_fixtures import pair_screen_request

    request = pair_screen_request()
    calls: list[int] = []
    original = routes_proof.single_plateau

    def counted(*args: Any, **kwargs: Any) -> Any:
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(routes_proof, "single_plateau", counted)
    server, thread = _start_server(store)
    try:
        full = _post(server.server_port, "/api/proof/run", {**request, "include_plateau": True})
        single = _post(server.server_port, "/api/proof/plateau", {**request, "scope": "single"})
        assert single["plateau"] == full["plateau"]
        assert (
            _post(server.server_port, "/api/proof/plateau", {**request, "scope": "single"})
            == single
        )
        assert len(calls) == 1
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
        store.close()


def test_cached_encoded_response_matches_fresh_plain_gzip_and_stream(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import gzip

    store = _prepare_http_store(tmp_path, monkeypatch)
    from perf_equivalence_fixtures import pair_screen_request

    calls: list[int] = []
    original = routes_proof.research_run

    def counted(*args: Any, **kwargs: Any) -> Any:
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(routes_proof, "research_run", counted)
    server, thread = _start_server(store)
    request = pair_screen_request()
    try:
        fresh = _post(server.server_port, "/api/proof/run", request)
        for headers in ({}, {"Accept-Encoding": "gzip"}, {"X-Progress-Stream": "1"}):
            conn = HTTPConnection("127.0.0.1", server.server_port, timeout=60)
            try:
                conn.request(
                    "POST",
                    "/api/proof/run",
                    json.dumps(request),
                    {"Content-Type": "application/json", **headers},
                )
                response = conn.getresponse()
                body = response.read()
                assert response.status == 200
                if response.getheader("Content-Encoding") == "gzip":
                    body = gzip.decompress(body)
                if headers.get("X-Progress-Stream"):
                    events = [json.loads(line) for line in body.splitlines()]
                    result = events[-1]
                    assert result["type"] == "result"
                    assert result["data"] == fresh
                else:
                    assert json.loads(body) == fresh
            finally:
                conn.close()
        assert len(calls) == 1
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
        store.close()
