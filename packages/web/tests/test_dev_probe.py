"""Loopback diagnostics preserve preferences and do not persist proof history."""

from __future__ import annotations

import json
import threading
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from mart_http_fixtures import publish_fixture_mart
from moex_spread_lab.core.settings import save_settings
from moex_spread_lab.core.w0 import W0Error
from moex_spread_lab.strategies.pair_screener import ScreenerInputs
from moex_spread_lab.web import routes_dev
from moex_spread_lab.web.request_locks import acquire_request_lock
from moex_spread_lab.web.server import ScreenerStore, make_handler
from proof_fixtures import two_calendar_windows


@pytest.fixture
def server(tmp_path):
    two_calendar_windows(tmp_path)
    publish_fixture_mart(tmp_path)
    save_settings(tmp_path, {"random_seed": 41})
    store = ScreenerStore(ScreenerInputs(tmp_path))
    http = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(store))
    thread = threading.Thread(target=http.serve_forever, daemon=True)
    thread.start()
    yield http.server_port, tmp_path
    http.shutdown()
    http.server_close()
    store.close()
    thread.join()


def request(port, method, path, body=None, headers=None):
    conn = HTTPConnection("127.0.0.1", port, timeout=30)
    try:
        hdr = dict(headers or {})
        if body is not None:
            hdr["Content-Type"] = "application/json"
        conn.request(method, path, json.dumps(body) if body is not None else None, hdr)
        resp = conn.getresponse()
        return resp.status, resp.read()
    finally:
        conn.close()


def test_health_is_loopback_only_even_with_preview_optin(server, monkeypatch):
    port, _ = server
    monkeypatch.setenv("MSL_ALLOWED_HOSTS", "*")
    status, raw = request(port, "GET", "/api/dev/health")
    assert status == 200 and json.loads(raw)["port"] == port and len(raw) < 2048
    assert request(port, "GET", "/api/dev/health", headers={"Host": "evil.test"})[0] == 403
    assert (
        request(
            port,
            "POST",
            "/api/dev/probe",
            {"action": "catalog"},
            headers={"Origin": "https://evil.test"},
        )[0]
        == 403
    )


def test_run_matches_existing_route_and_does_not_persist(server):
    port, root = server
    assert request(port, "GET", "/api/proof/catalog")[0] == 200
    analytics = root / "data/analytics"
    selection = {"asset": "SR", "pair": "SRH3/SRM3"}
    status, normal = request(port, "POST", "/api/proof/run", selection)
    assert status == 200
    before = {p.name: p.read_bytes() for p in analytics.glob("*") if p.is_file()}
    status, raw = request(
        port, "POST", "/api/dev/probe", {"action": "run", "payload": selection, "repeat": 2}
    )
    assert status == 200
    probe = json.loads(raw)
    assert probe["result"]["run_id"] == json.loads(normal)["run_id"]
    assert len(probe["telemetry"]["wall_ms"]) == 2 and len(raw) < 2048
    status, _ = request(
        port,
        "POST",
        "/api/dev/probe",
        {"action": "catalog", "settings_override": {"random_seed": 42}},
    )
    assert status == 200
    assert {p.name: p.read_bytes() for p in analytics.glob("*") if p.is_file()} == before


def test_validation_rejects_invalid_types_and_override(server):
    port, _ = server
    for body in (
        {"action": []},
        {"action": "catalog", "response_mode": []},
        {"action": "catalog", "repeat": 0},
        {"action": "catalog", "sample_worker_rss": 1},
        {"action": "catalog", "settings_override": {"random_seed": -1}},
    ):
        assert request(port, "POST", "/api/dev/probe", body)[0] == 400


def test_serving_writes_no_instance_record(server):
    port, root = server
    assert request(port, "GET", "/api/timeframes")[0] == 200
    assert not (root / "data/analytics/server-instance.json").exists()


def test_optimization_matches_saved_route_without_new_history(server):
    port, root = server
    selection = {"universe": "pair_screen", "pair": "CNYRUBF/CRZ6", "strategy": "mean_reversion"}
    status, raw = request(port, "POST", "/api/proof/optimize", selection)
    assert status == 200, raw
    normal = json.loads(raw)
    analytics = root / "data/analytics"
    before = {p.name: p.read_bytes() for p in analytics.glob("*") if p.is_file()}
    status, raw = request(
        port,
        "POST",
        "/api/dev/probe",
        {"action": "optimize", "payload": selection, "response_mode": "full"},
    )
    assert status == 200, raw
    result = json.loads(raw)
    diagnostic = result["result"]
    phases = result["telemetry"]["operation_phase_ms"]
    assert all(
        phases[key] > 0 for key in ("prepare_cohort", "search_trials", "final_report", "plateau")
    )
    assert diagnostic["run_id"] == normal["run_id"]
    assert diagnostic["selected_parameters"] == normal["selected_parameters"]
    assert {p.name: p.read_bytes() for p in analytics.glob("*") if p.is_file()} == before


def test_pool_census_counts_live_workers_only():
    assert routes_dev.pool_snapshot(SimpleNamespace(_proof=None))["active_pool_workers"] == 0
    live = SimpleNamespace(pid=17, is_alive=lambda: True)
    dead = SimpleNamespace(pid=18, is_alive=lambda: False)
    executor = SimpleNamespace(_processes={17: live, 18: dead})
    pool = SimpleNamespace(_worker_slots=[executor], _executor=None)
    store = SimpleNamespace(_proof=SimpleNamespace(_pool=pool))
    assert routes_dev.pool_snapshot(store) == {
        "pool_initialized": True,
        "worker_slots": 1,
        "active_pool_workers": 1,
    }


def test_probe_reports_real_request_thread_cache_lookups(server):
    port, _ = server
    selection = {
        "universe": "calendar_native",
        "asset": "SR",
        "pair": "SRH3/SRM3",
        "strategy": "zscore_mean_reversion",
    }
    status, raw = request(
        port, "POST", "/api/dev/probe", {"action": "run", "payload": selection, "repeat": 2}
    )
    assert status == 200, raw
    telemetry = json.loads(raw)["telemetry"]
    counts = telemetry["cache_metrics_main_thread"]
    assert counts["json_hits"] + counts["json_misses"] == 0
    assert counts["zscore_hits"] + counts["zscore_misses"] > 0
    assert telemetry["pool"]["active_pool_workers"] == 0


def test_worker_resource_sampling_is_labeled_and_handles_process_exit(monkeypatch):
    assert routes_dev._cpu_seconds("1-02:03:04.5") == 93784.5
    monkeypatch.setattr(
        routes_dev.subprocess,
        "run",
        lambda *args, **kwargs: SimpleNamespace(stdout=" 10 1234 01:02.50\n"),
    )
    assert routes_dev.worker_resources({10, 11}) == {
        "sampled_workers": 1,
        "rss_kb": 1234,
        "cpu_lifetime_ms": 62500,
        "complete": False,
    }
    assert routes_dev.worker_resources(set())["complete"] is True


def test_pool_probe_worker_metrics_and_exact_windows_parity(server, monkeypatch):
    monkeypatch.setenv("MOEX_PROOF_FORCE_POOL", "1")
    monkeypatch.setenv("MOEX_PROOF_WORKERS", "2")
    port, root = server
    common = {"universe": "calendar_native", "asset": "SR", "strategy": "zscore_mean_reversion"}
    payload = {
        "requests": [
            {**common, "pair": "SRH3/SRM3"},
            {**common, "pair": "SRM3/SRU3"},
            {"universe": "pair_screen", "pair": "CNYRUBF/CRZ6", "strategy": "mean_reversion"},
        ]
    }
    analytics = root / "data/analytics"
    status, raw = request(port, "POST", "/api/proof/windows", payload)
    assert status == 200, raw
    normal = json.loads(raw)
    before = {p.name: p.read_bytes() for p in analytics.glob("*") if p.is_file()}
    status, raw = request(
        port,
        "POST",
        "/api/dev/probe",
        {
            "action": "windows",
            "payload": payload,
            "response_mode": "full",
            "repeat": 2,
            "sample_worker_rss": True,
        },
    )
    assert status == 200, raw
    probe = json.loads(raw)
    assert probe["result"] == normal
    sampled = probe["telemetry"]["worker_rss_sampling"]
    assert sampled["sampler_stopped"] and sampled["samples"] >= 1
    assert sampled["max_workers_sampled"] == 2 and sampled["peak_sampled_pool_rss_kb"] > 0
    workers = probe["telemetry"]["worker_task_metrics"]
    assert workers["tasks"] >= 4 and workers["workers"] == 2
    assert sum(workers["cache"].values()) > 0
    assert workers["cpu_user_ms"] >= 0 and workers["cpu_sys_ms"] >= 0
    assert {p.name: p.read_bytes() for p in analytics.glob("*") if p.is_file()} == before


def test_optional_rss_sampling_keeps_simple_probe_compact(server):
    port, _ = server
    status, raw = request(
        port, "POST", "/api/dev/probe", {"action": "catalog", "sample_worker_rss": True}
    )
    assert status == 200 and len(raw) < 2048
    sampled = json.loads(raw)["telemetry"]["worker_rss_sampling"]
    assert sampled["sampler_stopped"] and sampled["samples"] >= 1


def test_health_reports_read_only_cache_count_and_private_binary_path(server):
    port, root = server
    cache = root / "data/spread-history-cache"
    cache.mkdir(parents=True, exist_ok=True)
    before = sum(p.is_file() for p in cache.glob("*.json"))
    (cache / "health-test.json").write_text("{}")
    (cache / "ignore.txt").write_text("not json")
    (cache / "directory.json").mkdir()
    status, raw = request(port, "GET", "/api/dev/health")
    data = json.loads(raw)
    assert status == 200 and len(raw) < 2048
    assert data["data"]["calendar_cache_json_files"] == before + 1
    path = data["fastcore_path"]
    assert (path is not None) == data["fastcore_compiled"]
    if path:
        assert path.startswith(("$ROOT/", "$EXTERNAL/"))
        assert str(root) not in path


def test_probe_uses_shared_fail_fast_lock_and_preserves_busy_error():
    lock = threading.Lock()
    lock.acquire()
    store = SimpleNamespace(proof_search_lock=lock, proof=object())
    try:
        with pytest.raises(W0Error, match="optimize is busy"):
            routes_dev._execute(store, "optimize", {}, None, lambda: None)
        assert lock.locked()
    finally:
        lock.release()


def test_request_lock_cancellation_polls_and_releases_after_acquisition():
    held = threading.Lock()
    held.acquire()
    checks = 0

    def disconnected():
        nonlocal checks
        checks += 1
        raise ConnectionAbortedError("client disconnected")

    with (
        pytest.raises(ConnectionAbortedError, match="client disconnected"),
        acquire_request_lock(held, check_cancelled=disconnected),
    ):
        pytest.fail("a disconnected client must not acquire the lock")
    assert checks == 1
    assert held.locked()
    held.release()

    free = threading.Lock()
    with (
        pytest.raises(ConnectionAbortedError, match="client disconnected"),
        acquire_request_lock(free, check_cancelled=disconnected),
    ):
        pytest.fail("cancellation after acquisition must abort the request")
    assert not free.locked()


def test_profile_has_twenty_rows_without_global_truncation(server):
    port, _ = server
    status, raw = request(port, "POST", "/api/dev/probe", {"action": "catalog", "profile": True})
    assert status == 200
    profile = json.loads(raw)["telemetry"]["profile"]
    assert "List reduced from" in profile and "due to restriction <20>" in profile
    assert sum("(" in line and ")" in line for line in profile.splitlines()) >= 20


def test_diagnostic_missing_cache_and_missing_binary(tmp_path, monkeypatch):
    assert routes_dev.calendar_cache_count(tmp_path) == 0
    monkeypatch.setattr(routes_dev._fastcore_loader, "__file__", str(tmp_path / "loader.py"))
    assert routes_dev.fastcore_binary(tmp_path) == (False, None)


def test_peak_and_incomplete_samples(monkeypatch):
    values = iter(
        [
            {"worker_resources": {"complete": True, "rss_kb": 100, "sampled_workers": 2}},
            {"worker_resources": {"complete": False, "rss_kb": 900, "sampled_workers": 1}},
            {"worker_resources": {"complete": True, "rss_kb": 125, "sampled_workers": 1}},
        ]
    )
    monkeypatch.setattr(routes_dev, "pool_snapshot", lambda *args, **kwargs: next(values))
    sampler = routes_dev.WorkerRSSSampler(object())
    for _ in range(3):
        sampler.sample_once()
    assert sampler.snapshot() == {
        "sample_interval_ms": 100,
        "samples": 2,
        "incomplete_samples": 1,
        "max_workers_sampled": 2,
        "sampler_stopped": True,
        "peak_sampled_pool_rss_kb": 125,
    }


def test_disabled_and_exception_cleanup(monkeypatch):
    monkeypatch.setattr(
        routes_dev,
        "pool_snapshot",
        lambda *a, **k: {"worker_resources": {"complete": True, "rss_kb": 0, "sampled_workers": 0}},
    )
    with routes_dev.sample_worker_rss(object(), False) as disabled:
        assert disabled is None
    with pytest.raises(ValueError), routes_dev.sample_worker_rss(object(), True) as sampler:
        raise ValueError("failure")
    assert sampler is not None and not sampler.is_alive()
    assert sampler.snapshot()["samples"] >= 1
    settled = sampler.snapshot()
    sampler.close()  # idempotent: no second final sample after exceptional exit
    assert sampler.snapshot() == settled
    with pytest.raises(RuntimeError, match="already closed"):
        sampler.start()


def test_close_without_start_is_idempotent_and_forbids_late_start():
    sampler = routes_dev.WorkerRSSSampler(object())
    sampler.close()
    sampler.close()
    assert not sampler.is_alive()
    assert sampler.snapshot()["samples"] == 0
    assert sampler.snapshot()["sampler_stopped"] is True
    with pytest.raises(RuntimeError, match="already closed"):
        sampler.start()


def test_stuck_sampler_skips_final_sample_and_reports_unstopped(monkeypatch):
    entered = threading.Event()
    release = threading.Event()
    drained = threading.Event()
    calls = 0

    def blocking_snapshot(*args, **kwargs):
        nonlocal calls
        calls += 1
        try:
            if calls == 1:
                entered.set()
                release.wait(timeout=5)
        finally:
            drained.set()
        return {"worker_resources": {"complete": True, "rss_kb": 64, "sampled_workers": 1}}

    # join(0) is a pure liveness check: no wall-clock sleep needed to test the stuck path.
    monkeypatch.setattr(routes_dev, "DEV_PROBE_RSS_JOIN_S", 0)
    monkeypatch.setattr(routes_dev, "pool_snapshot", blocking_snapshot)
    sampler = routes_dev.WorkerRSSSampler(object(), interval=0.01)
    sampler.start()
    try:
        assert entered.wait(timeout=2)
        sampler.close()
        assert calls == 1  # no main-thread sample while the worker is still inside pool_snapshot
        assert sampler.is_alive()
        assert sampler.snapshot() == {
            "sample_interval_ms": 10,
            "samples": 0,
            "incomplete_samples": 0,
            "max_workers_sampled": 0,
            "sampler_stopped": False,
            "peak_sampled_pool_rss_kb": None,
        }
    finally:
        release.set()
    assert drained.wait(timeout=2)


def test_probe_p95_reports_the_maximum_honestly_for_small_repeats() -> None:
    """#346: with `repeat` capped at 10 the nearest-rank p95 *is* the max, so say so."""
    durations = [float(v) for v in range(1, 11)]
    assert routes_dev.p95(durations) == max(durations) == 10.0
    assert routes_dev.p95([5.0]) == 5.0
    wide = [float(v) for v in range(1, 101)]
    assert routes_dev.p95(wide) == 95.0


def test_probe_telemetry_flags_p95_as_max_and_reports_max_ms(server) -> None:
    port, _ = server
    status, raw = request(port, "POST", "/api/dev/probe", {"action": "catalog", "repeat": 3})
    assert status == 200, raw
    telemetry = json.loads(raw)["telemetry"]
    assert telemetry["p95_is_max"] is True
    assert telemetry["max_ms"] == max(telemetry["wall_ms"])
    assert telemetry["p95_ms"] == telemetry["max_ms"]
