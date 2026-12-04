"""Proofs bind an exhausted source query to exact bars, not a hypothetical calendar."""

import base64
import copy
import json

import pytest

from candle_evidence_fixtures import with_inventory
from moex_spread_lab.core.w0 import canonical_bytes, sha256_bytes
from moex_spread_lab.data.iss.candle_coverage import inventory_rows, verified_inventory
from moex_spread_lab.data.lake.iss_refresh import (
    IssRefreshFetcher,
    _covers,
    _merge,
    _merged_span,
)
from moex_spread_lab.data.lake.refresh_staging import RefreshStaging


def fixture_payload():
    return json.loads(
        with_inventory(
            json.dumps(
                {
                    "schema_version": "iss-candles.v1",
                    "secid": "CRU3",
                    "interval": 60,
                    "timeframe": "1h",
                    "from": "2022-11-01",
                    "till": "2022-12-06",
                    "rows": [
                        {"begin": stamp, "end": stamp, "close": 1}
                        for stamp in (
                            "2022-11-16 14:00:00",
                            "2022-11-29 20:00:00",
                            "2022-12-05 20:00:00",
                        )
                    ],
                }
            ).encode()
        )
    )


def test_sparse_source_inventory_does_not_invent_weekend_or_hourly_bars():
    payload = fixture_payload()
    assert verified_inventory(payload, "2022-11-01", "2022-12-06")
    assert _covers(payload, "2022-11-01", "2022-12-06", secid="CRU3", timeframe="1h")
    assert payload["candle_inventory"]["session_gaps"] == "not_assessed"


@pytest.mark.parametrize(
    "mutation", ["middle", "price", "raw", "terminal", "query", "interval", "legacy"]
)
def test_inventory_rejects_unexplained_modifications_even_with_new_rows_hash(mutation):
    payload = fixture_payload()
    if mutation == "middle":
        payload["rows"].pop(1)
    elif mutation == "price":
        payload["rows"][1]["close"] = 2
    elif mutation == "raw":
        payload["candle_inventory"]["receipts"][0]["raw_base64"] = base64.b64encode(b"{}").decode()
    elif mutation == "terminal":
        payload["candle_inventory"]["receipts"].pop()
    elif mutation == "query":
        payload["candle_inventory"]["query"]["from"] = "2022-11-02"
    elif mutation == "interval":
        payload["interval"] = 24
    else:
        payload.pop("candle_inventory")
    if "candle_inventory" in payload:
        payload["candle_inventory"]["rows_sha256"] = sha256_bytes(
            canonical_bytes(inventory_rows(payload["rows"]))
        )
    assert not verified_inventory(payload, "2022-11-01", "2022-12-06")
    assert not _covers(payload, "2022-11-01", "2022-12-06", secid="CRU3", timeframe="1h")


def test_proof_does_not_cover_extended_range():
    assert not verified_inventory(fixture_payload(), "2022-10-31", "2022-12-06")
    assert not verified_inventory(fixture_payload(), "2022-11-01", "2022-12-07")


def test_merge_replaces_authoritative_scope_instead_of_retaining_deleted_bar():
    existing = fixture_payload()
    fetched = copy.deepcopy(existing)
    fetched["rows"].pop(1)
    fetched = json.loads(with_inventory(json.dumps(fetched).encode()))
    fetched.update(retrieval={})
    existing["source_availability"] = {"schema_version": "iss-candle-availability.v1"}
    result = _merge(existing, fetched, "2022-11-01", "2022-12-06")
    assert "source_availability" not in result
    assert len(result["rows"]) == 2
    assert verified_inventory(result, "2022-11-01", "2022-12-06")


def test_endpoints_only_staging_without_evidence_fails_final_barrier(tmp_path):
    payload = fixture_payload()
    payload["rows"].pop(1)
    payload.pop("candle_inventory")
    seg = {
        "id": "CRU3/FAR|1h",
        "near": "CRU3",
        "far": "FAR",
        "timeframe": "1h",
        "window_from": "2022-11-01",
        "window_till": "2022-12-06",
    }
    files = {}
    for secid in ("CRU3", "FAR"):
        payload["secid"] = secid
        files[f"data/w1/candles/{secid}_1h.json"] = json.dumps(payload).encode()
    stage = RefreshStaging(tmp_path, {})
    stage.store(seg, files)
    report = {"obtained": True}
    stage.validate([seg], [report], None)
    assert report == {"obtained": False, "reason_code": "candle_retrieval_unverified"}
    assert not stage.available(seg)


def test_shared_receipts_are_replayed_once_but_each_window_is_checked(tmp_path, monkeypatch):
    from candle_evidence_fixtures import with_inventory
    from moex_spread_lab.data.lake import refresh_staging

    seg = {
        "id": "CRU3/FAR|1h",
        "near": "CRU3",
        "far": "FAR",
        "timeframe": "1h",
        "window_from": "2022-11-01",
        "window_till": "2022-12-06",
    }
    stage = RefreshStaging(tmp_path, {})
    files = {}
    for secid in ("CRU3", "FAR"):
        payload = fixture_payload()
        payload["secid"] = secid
        files[f"data/w1/candles/{secid}_1h.json"] = with_inventory(json.dumps(payload).encode())
    stage.store(seg, files)
    second = {**seg, "id": "second", "window_from": "2022-10-01"}
    stage.store(second, files)
    original = refresh_staging.prove_candle_file
    calls = []

    def counted(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(refresh_staging, "prove_candle_file", counted)
    reports = [{"obtained": True}, {"obtained": True}]
    stage.validate([seg, second], reports, None)
    assert len(calls) == 2
    assert reports[0]["obtained"]
    assert reports[1] == {"obtained": False, "reason_code": "candle_retrieval_unverified"}


def _span_payload(secid, first, last, stamps):
    return json.loads(
        with_inventory(
            json.dumps(
                {
                    "schema_version": "iss-candles.v1",
                    "secid": secid,
                    "interval": 60,
                    "timeframe": "1h",
                    "from": first,
                    "till": last,
                    "rows": [{"begin": stamp, "end": stamp, "close": 1} for stamp in stamps],
                }
            ).encode()
        )
    )


def test_merged_span_covers_every_retained_row():
    existing = _span_payload("CRU3", "2022-11-01", "2022-12-06", ("2022-12-05 20:00:00",))
    assert _merged_span(existing, "2022-11-29", "2022-12-13") == ("2022-11-01", "2022-12-13")
    assert _merged_span(existing, "2022-11-01", "2022-12-06") == ("2022-11-01", "2022-12-06")
    assert _merged_span(None, "2022-11-29", "2022-12-13") == ("2022-11-29", "2022-12-13")


def test_tail_refresh_refetches_the_whole_span_so_receipts_stay_verifiable(tmp_path):
    existing = _span_payload(
        "CRU3", "2022-11-01", "2022-12-06", ("2022-11-16 14:00:00", "2022-12-05 20:00:00")
    )
    path = tmp_path / "data/w1/candles/CRU3_1h.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(existing), encoding="utf-8")
    requested = []

    def request(secid, tf, start, end):
        requested.append((start, end))
        stamps = [
            stamp
            for stamp in ("2022-11-16 14:00:00", "2022-12-05 20:00:00", "2022-12-12 20:00:00")
            if start <= stamp[:10] <= end
        ]
        return _span_payload("CRU3", start, end, stamps) | {"retrieval": {}}

    fetcher = IssRefreshFetcher.__new__(IssRefreshFetcher)
    fetcher.root = tmp_path.resolve()
    fetcher.check_cancelled = lambda: None
    fetcher._request = request

    _, raw = fetcher._fetch_leg("CRU3", "1h", "2022-11-29", "2022-12-13")
    merged = json.loads(raw)
    assert requested == [("2022-11-01", "2022-12-13")]
    assert merged["from"] == "2022-11-01"
    assert merged["till"] == "2022-12-13"
    assert _covers(merged, "2022-11-01", "2022-12-13", secid="CRU3", timeframe="1h")
    assert verified_inventory(merged, "2022-11-01", "2022-12-13")
