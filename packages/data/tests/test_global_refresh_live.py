"""Explicit refresh integration: real pagination over a stub transport, never live HTTP."""

from __future__ import annotations

import io
import json
import threading
from dataclasses import replace
from typing import Any, ClassVar, cast
from urllib.parse import parse_qs, urlsplit

import pytest

from candle_evidence_fixtures import session_response, with_inventory
from mart_test_fixtures import add_mart_support
from moex_spread_lab.data import universe
from moex_spread_lab.data.lake import refresh_publication
from moex_spread_lab.data.lake.inputs_manifest import manifest_path, read_inputs_manifest
from moex_spread_lab.data.lake.iss_refresh import make_iss_fetcher
from moex_spread_lab.data.lake.refresh_orchestrator import (
    RefreshOptions,
    SegmentFetchResult,
    required_inputs,
    run_refresh,
)

PAIR = {"pair_id": "TEST/FAR", "near": "TEST", "far": "FAR"}
FIELDS = ["begin", "end", "open", "close", "high", "low", "value", "volume"]


class JsonResponse(io.BytesIO):
    status = 200
    headers: ClassVar = {"Content-Type": "application/json"}


def candle_transport(calls, *, empty=False, price=100):
    def opener(request, **_kwargs):
        # Unread availability envelopes are no longer fetched (#464).
        assert "/dates.json" not in request.full_url, request.full_url
        assert "/candleborders.json" not in request.full_url, request.full_url
        sessions = session_response(request.full_url)
        if sessions is not None:
            return JsonResponse(json.dumps(sessions).encode())
        if int(parse_qs(urlsplit(request.full_url).query)["start"][0]):
            return JsonResponse(json.dumps({"candles": {"columns": FIELDS, "data": []}}).encode())
        calls.append(request.full_url)
        dates = ("2026-06-01", "2026-06-02")
        rows = [
            [f"{day} 10:00:00", f"{day} 10:59:59", price, price, price, price, 200, 2]
            for day in dates
        ]
        return JsonResponse(
            json.dumps({"candles": {"columns": FIELDS, "data": [] if empty else rows}}).encode()
        )

    return opener


@pytest.fixture
def options(monkeypatch, tmp_path):
    monkeypatch.delenv("MOEX_OFFLINE_ONLY", raising=False)
    intake = tmp_path / "data/w1/current-intake.json"
    intake.parent.mkdir(parents=True)
    intake.write_text(
        json.dumps(
            {
                "instruments": [
                    {
                        "secid": s,
                        "lot_size": 1,
                        "tick_size": 1,
                        "tick_value": 1,
                        "initial_margin": 100,
                        "source_vintage": "test",
                        "expiry": "2027-01-01",
                    }
                    for s in ("TEST", "FAR")
                ]
            }
        )
    )
    add_mart_support(tmp_path)
    monkeypatch.setitem(universe.HISTORY_WINDOWS, PAIR["pair_id"], ("2026-06-01", "2026-06-02"))
    return RefreshOptions(
        registry=(PAIR,), timeframes=("1h",), sleep_fn=lambda _: None, as_of="2026-06-02"
    )


def refresh(root, options, calls, **transport_options):
    fetcher = make_iss_fetcher(
        root, options=options, opener=candle_transport(calls, **transport_options)
    )
    return run_refresh(root, fetcher, options=options)


def test_refresh_requests_only_candle_pages_and_writes_no_availability_envelope(tmp_path, options):
    every: list[str] = []
    transport = candle_transport([])

    def opener(request, **kwargs):
        every.append(request.full_url)
        return transport(request, **kwargs)

    fetcher = make_iss_fetcher(tmp_path, options=options, opener=opener)
    assert run_refresh(tmp_path, fetcher, options=options)["applied"]
    # Two legs x (first candle page + terminal empty page); no /dates or /candleborders.
    assert len(every) == 4
    assert all("/candles.json" in url for url in every)
    for secid in ("TEST", "FAR"):
        candle_file = json.loads((tmp_path / f"data/w1/candles/{secid}_1h.json").read_text())
        assert "source_availability" not in candle_file


def file_snapshot(root):
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in (root / "data/w1").rglob("*")
        if p.is_file()
    }


def test_live_adapter_publishes_manifest_and_noop_does_not_touch_inputs(tmp_path, options):
    calls = []
    report = refresh(tmp_path, options, calls)
    assert report["applied"], report
    assert len(calls) == 2
    assert all("interval=60" in url for url in calls)
    assert manifest_path(tmp_path) == tmp_path / "data/w1/inputs-manifest.json"
    manifest = read_inputs_manifest(tmp_path)
    assert manifest is not None
    assert manifest["pairs"][PAIR["pair_id"]]["1h"]["status"] == "usable"
    assert manifest["pairs"][PAIR["pair_id"]]["1h"]["retrieval"] == "verified"
    before = file_snapshot(tmp_path)
    marker = manifest_path(tmp_path).stat().st_mtime_ns
    calls.clear()
    report = refresh(tmp_path, options, calls)
    assert report["unchanged"]
    assert report["last_successful_check"]
    assert not calls
    assert file_snapshot(tmp_path) == before
    assert manifest_path(tmp_path).stat().st_mtime_ns == marker


def test_atomic_exchange_failure_keeps_old_generation(tmp_path, options, monkeypatch):
    assert refresh(tmp_path, options, [])["applied"]
    before = file_snapshot(tmp_path)

    def exchange_fails(*_args):
        raise OSError("simulated filesystem failure")

    monkeypatch.setattr(refresh_publication, "exchange_directories", exchange_fails)

    def changed(seg):
        files = {
            rel: with_inventory(raw.replace(b"100", b"101"))
            for rel, raw in before.items()
            if rel.endswith("_1h.json")
        }
        return SegmentFetchResult(True, payload_files=files)

    report = run_refresh(tmp_path, changed, options=options)
    assert report["reason_code"] == "publication_failed"
    assert file_snapshot(tmp_path) == before


def test_retry_empty_and_unavailable_history_block_all_apply(tmp_path, options):
    calls = []
    report = refresh(tmp_path, options, calls, empty=True)
    assert report["segments"][0]["reason_code"] == "empty_response"
    assert not (tmp_path / "data/w1/candles").exists()
    attempts = []
    real = make_iss_fetcher(tmp_path, options=options, opener=candle_transport([]))

    def transient(seg):
        attempts.append(seg["id"])
        return SegmentFetchResult(False, "retryable") if len(attempts) == 1 else real(seg)

    assert run_refresh(tmp_path, transient, options=options)["applied"]
    assert len(attempts) == 2
    before = file_snapshot(tmp_path)
    report = run_refresh(
        tmp_path, lambda _: SegmentFetchResult(False, "not_exists"), options=options
    )
    assert not report["applied"]
    assert file_snapshot(tmp_path) == before
    assert report["last_successful_check"]


def test_resume_rechecks_hashes_and_plan(tmp_path, options):
    good = make_iss_fetcher(tmp_path, options=options, opener=candle_transport([]))
    original = good(required_inputs(tmp_path, registry=(PAIR,), timeframes=("1h",))["required"][0])
    assert original.obtained

    # Successful staging survives an interrupted publication, but corrupt files cannot be trusted.
    def cancel():
        raise ConnectionAbortedError()

    with pytest.raises(ConnectionAbortedError):
        run_refresh(tmp_path, lambda _: original, options=options, check_cancelled=cancel)
    calls = []

    def failed_publish(*_args, **_kwargs):
        raise OSError("blocked")

    from unittest.mock import patch

    with patch("moex_spread_lab.data.lake.refresh_orchestrator.publish_inputs", failed_publish):
        run_refresh(tmp_path, lambda _: original, options=options)
    staged = next((tmp_path / "data/analytics/refresh-staging").rglob("TEST_1h.json"))
    staged.write_text("corrupt")

    def counted(_seg):
        calls.append(True)
        return original

    invalid = run_refresh(tmp_path, counted, options=options)
    assert not invalid["applied"]
    assert invalid["segments"][0]["reason_code"] == "invalid_data"
    assert calls == []
    assert run_refresh(tmp_path, counted, options=options)["applied"]
    assert calls == [True]


def test_expiry_is_not_a_reason_to_discard_required_history(tmp_path, options):
    path = tmp_path / "data/w1/current-intake.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"instruments": [{"secid": "FAR", "expiry": "2026-06-02"}]}))
    plan = required_inputs(tmp_path, registry=(PAIR,), timeframes=("1h",), as_of="2026-11-28")
    assert len(plan["required"]) == 1
    assert plan["required"][0]["window_till"] == "2026-06-02"
    path.write_text(json.dumps({"instruments": [{"secid": "FAR", "expiry": "2026-05-01"}]}))
    assert not required_inputs(tmp_path, registry=(PAIR,))["required"]
    assert required_inputs(tmp_path, registry=(PAIR,), trading_days=set())["excluded_nature"]
    assert required_inputs(tmp_path, registry=(PAIR,), as_of="2025-01-01")["excluded_nature"]


def test_offline_and_missing_provider_never_fetch(tmp_path, options, monkeypatch):
    with pytest.raises(TypeError, match="not configured"):
        run_refresh(tmp_path, cast(Any, None), options=options)
    monkeypatch.setenv("MOEX_OFFLINE_ONLY", "1")
    calls = []
    result = refresh(tmp_path, options, calls)
    assert result["status"] == "offline_disabled"
    assert not calls


def test_cancel_after_download_never_publishes(tmp_path, options):
    real = make_iss_fetcher(tmp_path, options=options, opener=candle_transport([]))
    downloaded = False

    def fetch(seg):
        nonlocal downloaded
        result = real(seg)
        downloaded = True
        return result

    def cancelled():
        if downloaded:
            raise ConnectionAbortedError()

    with pytest.raises(ConnectionAbortedError):
        run_refresh(tmp_path, fetch, options=options, check_cancelled=cancelled)
    assert not (tmp_path / "data/w1/candles").exists()


def test_request_read_lock_delays_global_switch(tmp_path, options):
    assert refresh(tmp_path, options, [])["applied"]
    attempted, finished = threading.Event(), threading.Event()

    def publish():
        attempted.set()
        with refresh_publication.dataset_lock(tmp_path, exclusive=True):
            finished.set()

    with refresh_publication.dataset_lock(tmp_path):
        thread = threading.Thread(target=publish)
        thread.start()
        assert attempted.wait(2)
        assert not finished.wait(0.05)
    thread.join(2)
    assert finished.is_set()


def test_incremental_request_reuses_watermark_and_overlap(tmp_path, options, monkeypatch):
    assert refresh(tmp_path, options, [])["applied"]
    calls = []
    result = refresh(tmp_path, replace(options, as_of="2026-06-03"), calls)  # horizon moves
    assert result["applied"]
    assert len(calls) == 2
    assert all(parse_qs(urlsplit(url).query)["from"] == ["2026-06-01"] for url in calls)


def test_non_trading_exclusions_allow_atomic_empty_required_set(tmp_path, options):
    opts = replace(options, trading_days=set())
    result = refresh(tmp_path, opts, [])
    assert result["applied"]
    assert result["total_required"] == 0


def test_successful_exchange_replaces_both_legs_and_manifest(tmp_path, options):
    assert refresh(tmp_path, options, [])["applied"]
    before = file_snapshot(tmp_path)

    def revised(_seg):
        return SegmentFetchResult(
            True,
            payload_files={
                rel: with_inventory(raw.replace(b"100", b"101"))
                for rel, raw in before.items()
                if rel.endswith("_1h.json")
            },
        )

    result = run_refresh(tmp_path, revised, options=options)
    assert result["applied"], result
    after = file_snapshot(tmp_path)
    assert set(after) == set(before)
    assert all(
        after[rel] != raw
        for rel, raw in before.items()
        if rel.endswith(("_1h.json", "inputs-manifest.json"))
    )
    assert all(
        json.loads(raw)["rows"][0]["close"] == 101
        for rel, raw in after.items()
        if rel.endswith("_1h.json")
    )


@pytest.mark.parametrize(
    "message,reason_code,expected_code",
    [
        ("certificate verify failed in text only", "retryable", "retryable"),
        ("HTTP 404 is only diagnostic text", "retryable", "retryable"),
        ("HTTP 403 is only diagnostic text", "invalid_data", "invalid_data"),
        ("HTTP 429 is only diagnostic text", "not_exists", "not_exists"),
    ],
)
def test_source_failure_classification_uses_structured_code(
    tmp_path, options, message, reason_code, expected_code
):
    from moex_spread_lab.data.iss.iss_http import IssIntakeError

    def fail(*_args, **_kwargs):
        raise IssIntakeError(message, reason_code=reason_code)

    fetch = make_iss_fetcher(tmp_path, options=options, opener=fail)
    opts = replace(options, max_retries=0)
    result = run_refresh(tmp_path, fetch, options=opts)
    assert result["segments"][0]["reason_code"] == expected_code
    assert not (tmp_path / "data/w1/candles").exists()


@pytest.mark.parametrize("provide", [True, False])
def test_refresh_requires_exact_specifications_and_publishes_them_atomically(
    tmp_path, options, provide
):
    intake = tmp_path / "data/w1/current-intake.json"
    payload = json.loads(intake.read_text())
    payload["instruments"] = [r for r in payload["instruments"] if r["secid"] != "FAR"]
    intake.write_text(json.dumps(payload))
    before = file_snapshot(tmp_path)
    candles = candle_transport([])
    requests = []

    def opener(request, **kwargs):
        requests.append(request.full_url)
        if any(part in request.full_url for part in ("/candles.",)):
            return candles(request, **kwargs)
        if "/engines/" not in request.full_url:
            fields = {
                "SECID": "FAR",
                "LOTSIZE": "10",
                "UNIT": "в российских рублях за 1 единицу",
                "LSTDELDATE": "2027-01-01",
            }
            return JsonResponse(
                json.dumps(
                    {
                        "description": {
                            "columns": ["name", "value"],
                            "data": list(fields.items()) if provide else [],
                        }
                    }
                ).encode()
            )
        columns = ["SECID", "LASTDELDATE", "LOTVOLUME", "MINSTEP", "STEPPRICE", "INITIALMARGIN"]
        rows = [["FAR", "2027-01-01", 10, 0.1, 1, 200]] if provide else []
        return JsonResponse(
            json.dumps(
                {
                    "securities": {"columns": columns, "data": rows},
                    "marketdata": {"columns": [], "data": []},
                }
            ).encode()
        )

    fetch = make_iss_fetcher(tmp_path, options=options, opener=opener)
    result = run_refresh(tmp_path, fetch, options=options)
    if not provide:
        assert not result["applied"]
        assert result["segments"][-1] == {
            "id": "contract:FAR",
            "obtained": False,
            "reason_code": "contract_terms_missing",
        }
        assert file_snapshot(tmp_path) == before
        return
    assert result["applied"]
    from moex_spread_lab.core.w0 import load_contracts

    terms, _ = load_contracts(intake, "TEST", "FAR")
    assert terms["FAR"]["lot_size"] == 10
    archived = json.loads((tmp_path / "data/w1/historical-contracts.json").read_text())
    row = archived["instruments"][0]
    assert row["secid"] == "FAR"
    assert row["source"]["raw_response_sha256"]
    assert row["historical_evidence"] is False
    assert sum("/securities/FAR.json" in r for r in requests) == 2


@pytest.mark.parametrize("compatible", [True, False])
def test_description_primary_tick_fallback_and_atomic_admission(tmp_path, options, compatible):
    intake = tmp_path / "data/w1/current-intake.json"
    payload = json.loads(intake.read_text())
    payload["instruments"] = [r for r in payload["instruments"] if r["secid"] != "FAR"]
    intake.write_text(json.dumps(payload))
    before = file_snapshot(tmp_path)
    calls = []
    candles = candle_transport([])

    def opener(request, **kwargs):
        url = request.full_url
        calls.append(url)
        if "/candles." in url:
            return candles(request, **kwargs)
        if "/engines/" not in url:
            fields = {
                "SECID": "FAR",
                "LOTSIZE": "1000",
                "UNIT": "в российских рублях за 1 юань",
                "LSTDELDATE": "2025-03-20",
                "ASSETCODE": "CNY",
            }
            result = {"description": {"columns": ["name", "value"], "data": list(fields.items())}}
        else:
            columns = ["SECID", "LASTDELDATE", "LOTVOLUME", "MINSTEP", "STEPPRICE", "ASSETCODE"]
            rows = (
                []
                if "/FAR.json" in url
                else [["CRZ9", "2099-12-20", 1000 if compatible else 100, 0.001, 999, "CNY"]]
            )
            result = {
                "securities": {"columns": columns, "data": rows},
                "marketdata": {"columns": [], "data": []},
            }
        return JsonResponse(json.dumps(result).encode())

    fetch = make_iss_fetcher(tmp_path, options=options, opener=opener)
    result = run_refresh(tmp_path, fetch, options=options)
    assert result["applied"] is compatible
    assert any("/iss/securities/FAR.json" in u for u in calls)
    if not compatible:
        assert file_snapshot(tmp_path) == before
        return
    archived = json.loads((tmp_path / "data/w1/historical-contracts.json").read_text())
    row = archived["instruments"][0]
    assert row["tick_value"] == 1
    assert row["initial_margin"] is None
    assert row["tick_size_source"]["secid"] == "CRZ9"
    assert result["segments"][-1] == {
        "id": "contract:FAR",
        "obtained": True,
        "reason_code": "current_contract_tick_fallback",
        "donor_secid": "CRZ9",
    }
