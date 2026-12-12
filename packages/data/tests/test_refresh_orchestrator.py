"""Tests for global refresh orchestrator: A/B/C required set, resumability, atomicity, idempotency."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from candle_evidence_fixtures import with_inventory
from mart_test_fixtures import add_mart_support
from moex_spread_lab.data import universe as _universe
from moex_spread_lab.data.lake import refresh_orchestrator
from moex_spread_lab.data.lake.inputs_manifest import read_inputs_manifest
from moex_spread_lab.data.lake.iss_refresh import IssRefreshFetcher
from moex_spread_lab.data.lake.refresh_orchestrator import (
    RefreshOptions,
    SegmentFetchResult,
    read_last_refresh_report,
    required_inputs,
    run_refresh,
)


def _candle_bytes(secid: str, interval: int, vol: int = 200) -> bytes:
    return with_inventory(
        json.dumps(
            {
                "schema_version": "iss-candles.v1",
                "secid": secid,
                "interval": interval,
                "timeframe": "1d" if interval == 24 else "1h",
                "rows": [
                    {
                        "begin": "2026-06-01 00:00:00",
                        "end": "2026-06-01 23:59:59",
                        "open": 100.0,
                        "close": 100.0,
                        "volume": vol,
                    },
                    {
                        "begin": "2026-06-02 00:00:00",
                        "end": "2026-06-02 23:59:59",
                        "open": 101.0,
                        "close": 101.0,
                        "volume": vol,
                    },
                ],
            }
        ).encode("utf-8")
    )


def test_required_inputs_separates_a_b_c_classes(tmp_path: Path) -> None:
    p0, p1 = _universe.PAIRS[0], _universe.PAIRS[1]
    intake = tmp_path / "data/w1/current-intake.json"
    intake.parent.mkdir(parents=True, exist_ok=True)
    intake.write_text(
        json.dumps(
            {
                "instruments": [
                    {"secid": p0["far"], "expiry": "2024-01-01"},
                    {"secid": p1["far"], "expiry": "2027-01-01"},
                ]
            }
        ),
        encoding="utf-8",
    )
    plan = required_inputs(tmp_path, registry=(p0, p1), timeframes=("1d",), as_of="2026-06-01")
    assert len(plan["excluded_nature"]) == 1
    assert plan["excluded_nature"][0]["pair_id"] == p0["pair_id"]
    assert len(plan["required"]) == 1
    assert plan["required"][0]["pair_id"] == p1["pair_id"]


def test_zero_tolerance_one_missing_blocks_entire_apply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("MOEX_OFFLINE_ONLY", raising=False)
    p0, p1 = _universe.PAIRS[0], _universe.PAIRS[1]

    def fetcher(seg: dict[str, object]) -> SegmentFetchResult:
        if seg["pair_id"] == p0["pair_id"]:
            return SegmentFetchResult(
                obtained=True,
                payload_files={
                    f"data/w1/candles/{p0['near']}_1d.json": _candle_bytes(p0["near"], 24),
                    f"data/w1/candles/{p0['far']}_1d.json": _candle_bytes(p0["far"], 24),
                },
            )
        return SegmentFetchResult(obtained=False, reason_code="source_refused")

    opts = RefreshOptions(registry=(p0, p1), timeframes=("1d",), sleep_fn=lambda _: None)
    report = run_refresh(tmp_path, fetcher, options=opts)
    assert report["applied"] is False
    assert "Сохранённые данные не изменены" in report["message"]
    assert read_inputs_manifest(tmp_path) is None
    assert not (tmp_path / f"data/w1/candles/{p0['near']}_1d.json").exists()
    assert read_last_refresh_report(tmp_path) == report


def test_resumable_download_and_idempotent_sha256_apply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("MOEX_OFFLINE_ONLY", raising=False)
    p0, p1 = _universe.PAIRS[0], _universe.PAIRS[1]
    add_mart_support(tmp_path, {p[leg] for p in (p0, p1) for leg in ("near", "far")})
    calls: list[str] = []

    def flaky_fetcher(seg: dict[str, object]) -> SegmentFetchResult:
        calls.append(str(seg["id"]))
        if seg["pair_id"] == p1["pair_id"] and len(calls) <= 2:
            return SegmentFetchResult(obtained=False, reason_code="not_exists")
        near, far = str(seg["near"]), str(seg["far"])
        return SegmentFetchResult(
            obtained=True,
            payload_files={
                f"data/w1/candles/{near}_1d.json": _candle_bytes(near, 24, vol=200),
                f"data/w1/candles/{far}_1d.json": _candle_bytes(far, 24, vol=200),
            },
        )

    opts = RefreshOptions(registry=(p0, p1), timeframes=("1d",), sleep_fn=lambda _: None)
    # First run: p0 succeeds and is staged, p1 fails -> not applied
    r1 = run_refresh(tmp_path, flaky_fetcher, options=opts)
    assert r1["applied"] is False
    assert calls == [f"{p0['pair_id']}|1d", f"{p1['pair_id']}|1d"]

    # Second run resumes: p0 is NOT re-fetched, p1 succeeds -> applied atomically
    r2 = run_refresh(tmp_path, flaky_fetcher, options=opts)
    assert r2["applied"] is True
    assert calls == [f"{p0['pair_id']}|1d", f"{p1['pair_id']}|1d", f"{p1['pair_id']}|1d"]
    first_sha = r2["manifest_sha256"]

    # Third run with identical content -> idempotent, nothing to update
    r3 = run_refresh(tmp_path, flaky_fetcher, options=opts)
    assert r3["applied"] is False
    assert r3["unchanged"] is True
    assert r3["message"] == "Проверено. Новых данных нет"
    assert r3["manifest_sha256"] == first_sha

    # Fourth run with revised volume -> content digest changed -> must apply
    def revised_fetcher(seg: dict[str, object]) -> SegmentFetchResult:
        near, far = str(seg["near"]), str(seg["far"])
        return SegmentFetchResult(
            obtained=True,
            payload_files={
                f"data/w1/candles/{near}_1d.json": _candle_bytes(near, 24, vol=999),
                f"data/w1/candles/{far}_1d.json": _candle_bytes(far, 24, vol=999),
            },
        )

    r4 = run_refresh(tmp_path, revised_fetcher, options=opts)
    assert r4["applied"] is True
    assert r4["manifest_sha256"] != first_sha


@pytest.mark.parametrize("invalidate", [None, "corrupt", "baseline"])
def test_manual_retry_reuses_only_valid_staging_after_exhausted_attempts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, invalidate: str | None
) -> None:
    monkeypatch.delenv("MOEX_OFFLINE_ONLY", raising=False)
    p0, p1 = _universe.PAIRS[:2]
    add_mart_support(tmp_path, {p[leg] for p in (p0, p1) for leg in ("near", "far")})
    calls: list[str] = []
    delays: list[float] = []
    unavailable = True

    def fetcher(seg: dict[str, object]) -> SegmentFetchResult:
        calls.append(str(seg["id"]))
        if seg["pair_id"] == p1["pair_id"] and unavailable:
            return SegmentFetchResult(obtained=False, reason_code="retryable")
        return SegmentFetchResult(
            obtained=True,
            payload_files={
                f"data/w1/candles/{seg[leg]}_1d.json": _candle_bytes(str(seg[leg]), 24)
                for leg in ("near", "far")
            },
        )

    options = RefreshOptions(
        registry=(p0, p1), timeframes=("1d",), rate_limit_sec=0, sleep_fn=delays.append
    )
    first, missing = f"{p0['pair_id']}|1d", f"{p1['pair_id']}|1d"
    for expected_calls in ([first, missing, missing, missing], [missing, missing, missing]):
        calls.clear()
        delays.clear()
        report = run_refresh(tmp_path, fetcher, options=options)
        assert report["status"] == "failed"
        assert report["segments"][1]["reason_code"] == "retryable"
        assert calls == expected_calls
        assert delays == [0.25, 0.5]
        assert not report["applied"]
        assert read_inputs_manifest(tmp_path) is None
        assert not (tmp_path / "data/w1/candles").exists()
    if invalidate == "corrupt":
        staged_file = next((tmp_path / "data/analytics/refresh-staging").rglob("*_1d.json"))
        staged_file.write_bytes(b"corrupt")
    elif invalidate == "baseline":
        marker = tmp_path / "data/w1/current-intake.json"
        payload = json.loads(marker.read_text())
        marker.write_text(json.dumps({**payload, "marker": "changed"}))
    unavailable = False
    calls.clear()
    report = run_refresh(tmp_path, fetcher, options=options)
    if invalidate == "corrupt":
        assert not report["applied"]
        assert calls == [missing]
        assert report["segments"][0]["reason_code"] == "invalid_data"
        calls.clear()
        report = run_refresh(tmp_path, fetcher, options=options)
        assert calls == [first]
        assert report["applied"]
        return
    assert report["applied"]
    assert calls == ([missing] if invalidate is None else [first, missing])
    assert report["segments"][0]["resumed"] is (invalidate is None)
    assert read_inputs_manifest(tmp_path) is not None


def test_validation_is_deferred_and_unique_files_are_parsed_once(tmp_path, monkeypatch):
    from moex_spread_lab.data.lake import refresh_staging

    monkeypatch.delenv("MOEX_OFFLINE_ONLY", raising=False)
    p0, p1 = _universe.PAIRS[:2]
    add_mart_support(tmp_path, {p[leg] for p in (p0, p1) for leg in ("near", "far")})
    fetched = []
    parsed = []
    original = refresh_staging.read_legacy_series

    def read(path, **kwargs):
        assert len(fetched) == 2
        parsed.append(str(path))
        return original(path, **kwargs)

    def fetch(seg):
        fetched.append(seg["id"])
        return SegmentFetchResult(
            True,
            payload_files={
                f"data/w1/candles/{seg[leg]}_1d.json": _candle_bytes(seg[leg], 24)
                for leg in ("near", "far")
            },
        )

    monkeypatch.setattr(refresh_staging, "read_legacy_series", read)
    progress = []
    report = run_refresh(
        tmp_path,
        fetch,
        options=RefreshOptions(
            registry=(p0, p1),
            timeframes=("1d",),
            sleep_fn=lambda _: None,
        ),
        on_progress=progress.append,
    )
    assert report["applied"]
    assert len(parsed) == len(set(parsed)) == len({p0["near"], p0["far"], p1["near"], p1["far"]})
    assert any(p.get("current") == 2 and p["stage"] == "validating" for p in progress)
    assert "staged_validation" in report["phase_timings_seconds"]
    assert "verify_active" in report["phase_timings_seconds"]
    percents = [p["percent"] for p in progress if "percent" in p]
    assert percents == sorted(percents)


def test_failed_candle_segment_skips_contract_and_history_pulls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("MOEX_OFFLINE_ONLY", raising=False)
    p0, p1 = _universe.PAIRS[:2]
    calls: list[str] = []

    class Fetcher:
        def __call__(self, seg: dict[str, object]) -> SegmentFetchResult:
            if seg["pair_id"] == p0["pair_id"]:
                return SegmentFetchResult(obtained=False, reason_code="source_refused")
            return SegmentFetchResult(obtained=True, payload_files={})

        def prepare_contracts(self, _staging: Path, _segments: object) -> tuple[dict, list]:
            calls.append("contracts")
            return {}, []

        def prepare_history(self, _staging: Path, _segments: object, _progress: object) -> tuple:
            calls.append("history")
            return {}, []

    options = RefreshOptions(registry=(p0, p1), timeframes=("1d",), sleep_fn=lambda _: None)
    report = run_refresh(tmp_path, Fetcher(), options=options)
    assert report["status"] == "failed"
    assert calls == []


def test_staging_directories_of_other_days_are_pruned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("MOEX_OFFLINE_ONLY", raising=False)
    p0, _p1 = _universe.PAIRS[:2]
    stale = tmp_path / "data/analytics/refresh-staging/previous-day-scope"
    stale.mkdir(parents=True)
    (stale / "completed.json").write_text("{}", encoding="utf-8")

    def fetcher(_seg: dict[str, object]) -> SegmentFetchResult:
        return SegmentFetchResult(obtained=False, reason_code="source_refused")

    options = RefreshOptions(registry=(p0,), timeframes=("1d",), sleep_fn=lambda _: None)
    run_refresh(tmp_path, fetcher, options=options)
    assert not stale.exists()
    assert len(list((tmp_path / "data/analytics/refresh-staging").iterdir())) == 1


def test_refresh_report_is_written_once_with_timings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("MOEX_OFFLINE_ONLY", raising=False)
    p0, _p1 = _universe.PAIRS[:2]
    written: list[Path] = []
    real = refresh_orchestrator.atomic_write_json

    def counting(path: Path, payload: dict[str, Any]) -> None:
        written.append(path)
        real(path, payload)

    monkeypatch.setattr(refresh_orchestrator, "atomic_write_json", counting)

    def fetcher(_seg: dict[str, object]) -> SegmentFetchResult:
        return SegmentFetchResult(obtained=False, reason_code="source_refused")

    options = RefreshOptions(registry=(p0,), timeframes=("1d",), sleep_fn=lambda _: None)
    run_refresh(tmp_path, fetcher, options=options)
    assert written == [refresh_orchestrator.report_path(tmp_path)]


def test_transient_leg_failure_recovers_and_success_is_reused(monkeypatch) -> None:
    attempts: list[tuple[str, str]] = []
    shared_attempts = 0

    def fake_leg(_self, secid, tf, _start, _end):
        nonlocal shared_attempts
        attempts.append((secid, tf))
        if secid == "CNYRUBF":
            shared_attempts += 1
            if shared_attempts == 1:
                return "retryable"
            return ("shared.json", b"shared")
        return (f"{secid}.json", secid.encode())

    monkeypatch.setattr(IssRefreshFetcher, "_fetch_leg", fake_leg)
    fetcher = IssRefreshFetcher.__new__(IssRefreshFetcher)
    fetcher.bounds = {}
    fetcher.completed = {}
    fetcher.failed = {}
    fetcher.last_failed_key = None
    fetcher.failure_detail = None
    fetcher.check_cancelled = lambda: None
    options = RefreshOptions(max_retries=1, base_delay=0, rate_limit_sec=0, sleep_fn=lambda _: None)
    shared = {
        "near": "CNYRUBF",
        "timeframe": "1d",
        "window_from": "2026-01-01",
        "window_till": "2026-06-01",
    }

    first = refresh_orchestrator._fetch_with_backoff({**shared, "far": "CRZ6"}, fetcher, options)
    second = refresh_orchestrator._fetch_with_backoff({**shared, "far": "CRH7"}, fetcher, options)
    assert first.obtained and second.obtained
    assert first.payload_files["shared.json"] == b"shared"
    assert second.payload_files["shared.json"] == b"shared"
    assert attempts == [("CNYRUBF", "1d"), ("CNYRUBF", "1d"), ("CRZ6", "1d"), ("CRH7", "1d")]


def test_exhausted_transient_leg_failure_is_cached_with_detail(monkeypatch) -> None:
    attempts: list[tuple[str, str]] = []

    def failing_leg(fetcher, secid, timeframe, _start, _end):
        attempts.append((secid, timeframe))
        fetcher.failure_detail = "HTTP 503: temporary outage"
        return "retryable"

    monkeypatch.setattr(IssRefreshFetcher, "_fetch_leg", failing_leg)
    fetcher = IssRefreshFetcher.__new__(IssRefreshFetcher)
    fetcher.bounds = {}
    fetcher.completed = {}
    fetcher.failed = {}
    fetcher.last_failed_key = None
    fetcher.failure_detail = None
    fetcher.check_cancelled = lambda: None
    options = RefreshOptions(max_retries=1, base_delay=0, rate_limit_sec=0, sleep_fn=lambda _: None)
    shared = {
        "near": "CNYRUBF",
        "timeframe": "1d",
        "window_from": "2026-01-01",
        "window_till": "2026-06-01",
    }

    first = refresh_orchestrator._fetch_with_backoff({**shared, "far": "CRZ6"}, fetcher, options)
    second = refresh_orchestrator._fetch_with_backoff({**shared, "far": "CRH7"}, fetcher, options)
    assert not first.obtained and not second.obtained
    assert (first.reason_code, second.reason_code) == ("retryable", "retryable")
    assert first.detail == second.detail == "HTTP 503: temporary outage"
    assert attempts == [("CNYRUBF", "1d"), ("CNYRUBF", "1d")]


def test_optional_provider_capabilities_are_explicit_and_partial_providers_still_work(
    tmp_path: Path,
) -> None:
    from moex_spread_lab.data.lake.refresh_orchestrator import _provider_capabilities

    def plain_provider(_segment: dict[str, Any]) -> SegmentFetchResult:
        return SegmentFetchResult(False, "source_refused")

    class ContractsOnly:
        def __call__(self, _segment: dict[str, Any]) -> SegmentFetchResult:
            return SegmentFetchResult(False, "source_refused")

        def prepare_contracts(self, _staging, _segments):
            return {}, []

    class HistoryOnly:
        def __call__(self, _segment: dict[str, Any]) -> SegmentFetchResult:
            return SegmentFetchResult(False, "source_refused")

        def prepare_history(self, _staging, _segments, _progress=None):
            return {}, []

    plain = _provider_capabilities(plain_provider)
    contracts = _provider_capabilities(ContractsOnly())
    history = _provider_capabilities(HistoryOnly())
    assert plain.contracts is None and plain.history is None
    assert contracts.contracts is not None and contracts.history is None
    assert history.contracts is None and history.history is not None

    class CancellingContracts:
        def prepare_contracts(self, _staging, _segments):
            raise ConnectionAbortedError("client cancelled")

    with pytest.raises(ConnectionAbortedError, match="client cancelled"):
        refresh_orchestrator._collect_auxiliary(
            refresh_orchestrator.ProviderCapabilities(CancellingContracts(), None),
            {"required": []},
            tmp_path,
            False,
            None,
        )
