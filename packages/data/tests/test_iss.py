from __future__ import annotations

import hashlib
import http.client
import importlib
import json
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

from moex_spread_lab.data.iss import catalog
from moex_spread_lab.data.iss.catalog import (
    _candidate_status,
    _quote_quality,
    analyze_candle_pair,
    fetch_candle_coverage,
    fetch_candle_series,
    normalize_candles,
    normalize_iss_intake,
    write_timeframe_inventory,
)
from moex_spread_lab.data.iss.iss_http import (
    CANDLE_INTERVAL_LABELS,
    IssHistoryError,
    IssIntakeError,
    candles_url,
    fetch_history_json,
    fetch_json_with_raw,
    is_safe_component,
    rows,
)


@pytest.mark.parametrize("field", ["secid", "board"])
@pytest.mark.parametrize("bad", ["../escape", "X/Y", "X?z=1", "", ".", "..", "X\\Y"])
def test_candle_intake_rejects_unsafe_segments_without_request_or_cache(tmp_path, field, bad):
    calls = []
    args = {"secid": "SAFE-1._", "board": "RFUD", field: bad}
    with pytest.raises(IssIntakeError, match=field):
        fetch_candle_series(
            **args,
            interval=60,
            from_date="2026-01-01",
            till_date="2026-01-02",
            cache_dir=tmp_path,
            opener=lambda *a, **k: calls.append(a),
        )
    assert not calls
    assert not list(tmp_path.rglob("*"))


@pytest.mark.parametrize("value", ["ABC", "Abc-1._", "_", "...", "12"])
def test_safe_candle_identifiers_are_accepted(value):
    assert is_safe_component(value)


def test_candle_url_quotes_path_segments():
    url = candles_url("https://iss.example", "R/F", "X?z=1", 60, "2026-01-01", "2026-01-02", 0)
    assert urlparse(url).path.endswith("/boards/R%2FF/securities/X%3Fz%3D1/candles.json")
    assert parse_qs(urlparse(url).query)["interval"] == ["60"]


def test_candle_interval_labels_match_iss_durations():
    durations = block(
        "interval duration",
        [[1, 60], [10, 600], [60, 3600], [24, 86400], [7, 604800], [31, 2678400], [4, 8035200]],
    )
    labels_by_duration = {
        60: "1m",
        600: "10m",
        3600: "1h",
        86400: "1d",
        604800: "1w",
        2678400: "1mo",
        8035200: "1q",
    }
    expected = {
        item["interval"]: labels_by_duration[item["duration"]]
        for item in rows(durations, "durations")
    }
    assert expected == CANDLE_INTERVAL_LABELS
    for interval, label in expected.items():
        row = normalize_candles(
            candles([[1, 1, 1, 1, 1, 1, "2026-01-01", "2026-03-31"]]),
            secid="TEST",
            interval=interval,
            url="u",
            received_at="t",
            raw_sha256="h",
        )[0]
        assert row["timeframe"] == label


@pytest.mark.parametrize("endpoint", ["candles", "history"])
def test_current_day_pages_are_refetched_and_reported(monkeypatch, tmp_path, endpoint):
    from moex_spread_lab.data.iss import iss_http

    day = "2026-11-26"
    monkeypatch.setattr(iss_http, "_cache_now", lambda: datetime(2026, 11, 26, 12, tzinfo=UTC))
    calls = []

    def opener(request, timeout):
        if endpoint == "candles" and int(parse_qs(urlparse(request.full_url).query)["start"][0]):
            return _Response(json.dumps(candles([])).encode())
        calls.append(1)
        count = 2 if len(calls) == 1 else 4
        if endpoint == "candles":
            payload = candles(
                [
                    [1, 1, 1, 1, 1, 1, f"{day} {h:02d}:00:00", f"{day} {h:02d}:59:59"]
                    for h in range(count)
                ]
            )
        else:
            payload = {
                "history": {
                    "columns": ["TRADEDATE", "CLOSE"],
                    "data": [[f"2026-11-{20 + h}", 1] for h in range(count)],
                }
            }
        if endpoint == "history":
            payload["history.cursor"] = {"columns": ["TOTAL"], "data": [[count]]}
        return _Response(json.dumps(payload).encode())

    def run():
        if endpoint == "candles":
            return fetch_candle_series(
                secid="TEST",
                interval=60,
                from_date=day,
                till_date=day,
                cache_dir=tmp_path,
                delay_seconds=0,
                opener=opener,
            )
        return iss_http.fetch_history(
            "TEST", day, day, cache_dir=tmp_path, delay_seconds=0, opener=opener
        )

    first, second = run(), run()
    assert (first["row_count"], second["row_count"]) == (2, 4)
    assert len(calls) == 2
    assert first["page_cache"][0] == {"start": 0, "source": "network"}
    assert second["page_cache"][0] == {"start": 0, "source": "network"}


@pytest.mark.parametrize("endpoint", ["candles", "history"])
def test_page_cached_during_session_is_refetched_after_rollover(monkeypatch, tmp_path, endpoint):
    from moex_spread_lab.data.iss import iss_http

    clock = [datetime(2026, 11, 26, 20, tzinfo=UTC)]
    monkeypatch.setattr(iss_http, "_cache_now", lambda: clock[0])
    calls = []

    def opener(request, timeout):
        if endpoint == "candles" and int(parse_qs(urlparse(request.full_url).query)["start"][0]):
            return _Response(json.dumps(candles([])).encode())
        calls.append(1)
        count = 1 if len(calls) == 1 else 2
        if endpoint == "candles":
            payload = candles(
                [
                    [1, 1, 1, 1, 1, 1, f"2026-11-26 {h:02d}:00:00", f"2026-11-26 {h:02d}:59:59"]
                    for h in range(count)
                ]
            )
        else:
            payload = {
                "history": {
                    "columns": ["TRADEDATE", "CLOSE"],
                    "data": [[f"2026-11-{20 + h}", 1] for h in range(count)],
                }
            }
        if endpoint == "history":
            payload["history.cursor"] = {"columns": ["TOTAL"], "data": [[count]]}
        return _Response(json.dumps(payload).encode())

    def run():
        args = ("2026-11-26", "2026-11-26")
        options = {"cache_dir": tmp_path, "delay_seconds": 0, "opener": opener}
        if endpoint == "candles":
            return fetch_candle_series(
                secid="TEST", interval=60, from_date=args[0], till_date=args[1], **options
            )
        return iss_http.fetch_history("TEST", *args, **options)

    assert run()["row_count"] == 1
    clock[0] += timedelta(hours=5)
    refreshed = run()
    assert refreshed["row_count"] == 2
    assert refreshed["page_cache"][0]["source"] == "network"
    assert run()["page_cache"][0]["source"] == "cache"
    assert len(calls) == 2


def test_offline_history_rejects_missing_and_unknown_vintage_without_network(tmp_path):
    from moex_spread_lab.data.iss import iss_http

    def no_network(*args, **kwargs):
        pytest.fail("offline mode must not attempt a network request")

    args = ("TEST", "2026-01-01", "2026-01-02")
    kwargs = {"cache_dir": tmp_path, "cache_only": True, "opener": no_network}
    with pytest.raises(iss_http.IssHistoryError, match="missing or unverified"):
        iss_http.fetch_history(*args, **kwargs)
    path = tmp_path / "TEST-2026-01-01-2026-01-02-0.json"
    path.write_text(
        json.dumps(
            {
                "url": iss_http.history_url(*args, 0),
                "payload": {"history": {"columns": ["TRADEDATE"], "data": [["2026-01-01"]]}},
            }
        )
    )
    with pytest.raises(iss_http.IssHistoryError, match="missing or unverified"):
        iss_http.fetch_history(*args, **kwargs)
    document = json.loads(path.read_text())
    document["cached_at"] = "2026-01-02T12:00:00+00:00"
    path.write_text(json.dumps(document))
    with pytest.raises(iss_http.IssHistoryError, match="missing or unverified"):
        iss_http.fetch_history(*args, **kwargs)


@pytest.mark.parametrize("endpoint", ["candles", "history"])
def test_open_day_request_finishing_after_midnight_is_not_reused(monkeypatch, tmp_path, endpoint):
    from moex_spread_lab.data.iss import iss_http

    clock = [datetime(2026, 11, 26, 20, 59, 59, tzinfo=UTC)]
    monkeypatch.setattr(iss_http, "_cache_now", lambda: clock[0])
    calls = []

    def opener(request, timeout):
        if endpoint == "candles" and int(parse_qs(urlparse(request.full_url).query)["start"][0]):
            return _Response(json.dumps(candles([])).encode())
        calls.append(1)
        clock[0] = datetime(2026, 11, 26, 21, 0, 1, tzinfo=UTC)
        if endpoint == "candles":
            payload = candles([[1, 1, 1, 1, 1, 1, "2026-11-26 12:00:00", "2026-11-26 12:59:59"]])
        else:
            payload = {
                "history": {"columns": ["TRADEDATE"], "data": [["2026-11-26"]]},
                "history.cursor": {"columns": ["TOTAL"], "data": [[1]]},
            }
        return _Response(json.dumps(payload).encode())

    def run():
        args = ("2026-11-26", "2026-11-26")
        options = {"cache_dir": tmp_path, "delay_seconds": 0, "opener": opener}
        if endpoint == "candles":
            return fetch_candle_series(
                secid="TEST", interval=60, from_date=args[0], till_date=args[1], **options
            )
        return iss_http.fetch_history("TEST", *args, **options)

    run()
    assert run()["page_cache"][0]["source"] == "network"
    assert len(calls) == 2


def test_history_eligibility_signature_tracks_clock_boundaries(tmp_path, monkeypatch):
    from moex_spread_lab.data.iss import iss_http
    from moex_spread_lab.data.iss.history_eligibility import history_eligibility_signature

    now = datetime(2026, 11, 28, 12, tzinfo=UTC)
    monkeypatch.setattr(iss_http, "_cache_now", lambda: now)
    path = tmp_path / "page.json"
    path.write_text(
        json.dumps(
            {
                "url": iss_http.history_url("TEST", "2026-01-01", "2026-01-02", 0),
                "cached_at": now.isoformat(),
            }
        )
    )
    first = history_eligibility_signature((tmp_path,))
    assert first == history_eligibility_signature((tmp_path,))
    monkeypatch.setattr(iss_http, "_cache_now", lambda: now + timedelta(days=1))
    assert first == history_eligibility_signature((tmp_path,))
    monkeypatch.setattr(iss_http, "_cache_now", lambda: now - timedelta(seconds=1))
    assert first != history_eligibility_signature((tmp_path,))


def test_cache_eligibility_and_capture_date_are_conservative(monkeypatch):
    from moex_spread_lab.data.iss import iss_http

    now = datetime(2026, 11, 28, 12, tzinfo=UTC)
    monkeypatch.setattr(iss_http, "_cache_now", lambda: now)
    recent = (now - timedelta(hours=1)).isoformat()
    assert iss_http.cache_page_is_eligible({"cached_at": recent}, "2026-11-27")
    assert not iss_http.cache_page_is_eligible({"cached_at": recent}, "2026-11-28")
    assert not iss_http.cache_page_is_eligible({"cached_at": recent}, "2026-11-29")
    assert iss_http.cache_page_is_eligible(
        {"cached_at": (now - timedelta(days=365)).isoformat()}, "2025-11-20"
    )
    assert not iss_http.cache_page_is_eligible(
        {"cached_at": (now + timedelta(seconds=1)).isoformat()}, "2026-11-20"
    )
    assert not iss_http.cache_page_is_eligible({"cached_at": "2026-11-28T00:00:00"}, "2026-11-20")
    assert not iss_http.cache_page_is_eligible(
        {"cached_at": "2026-11-27T12:00:00+00:00"}, "2026-11-27"
    )
    assert not iss_http.cache_page_is_eligible({}, "2026-11-20")
    assert not iss_http.cache_page_is_eligible({"cached_at": "invalid"}, "2026-11-20")


@pytest.mark.parametrize("endpoint", ["candles", "history"])
def test_closed_history_pages_reused_after_years_without_network(monkeypatch, tmp_path, endpoint):
    from moex_spread_lab.data.iss import iss_http

    clock = [datetime(2026, 2, 3, 12, tzinfo=UTC)]
    monkeypatch.setattr(iss_http, "_cache_now", lambda: clock[0])
    calls = []

    def opener(request, timeout):
        if endpoint == "candles" and int(parse_qs(urlparse(request.full_url).query)["start"][0]):
            return _Response(json.dumps(candles([])).encode())
        calls.append(1)
        payload = (
            candles([[1, 1, 1, 1, 1, 1, "2026-02-01 12:00:00", "2026-02-01 12:59:59"]])
            if endpoint == "candles"
            else {
                "history": {"columns": ["TRADEDATE"], "data": [["2026-02-01"]]},
                "history.cursor": {"columns": ["TOTAL"], "data": [[1]]},
            }
        )
        return _Response(json.dumps(payload).encode())

    def run(cache_only=False):
        opts = {"cache_dir": tmp_path, "delay_seconds": 0, "opener": opener}
        if endpoint == "candles":
            return fetch_candle_series(
                secid="TEST", interval=60, from_date="2026-02-01", till_date="2026-02-01", **opts
            )
        return iss_http.fetch_history(
            "TEST", "2026-02-01", "2026-02-01", cache_only=cache_only, **opts
        )

    assert run()["page_cache"][0]["source"] == "network"
    clock[0] += timedelta(days=730)
    assert run()["page_cache"][0]["source"] == "cache"
    if endpoint == "history":
        assert run(cache_only=True)["page_cache"][0]["source"] == "cache"
    assert len(calls) == 1


def test_offline_history_missing_cursor_page_fails_closed(monkeypatch, tmp_path):
    from moex_spread_lab.data.iss import iss_http

    monkeypatch.setattr(iss_http, "_cache_now", lambda: datetime(2028, 1, 1, tzinfo=UTC))
    args = ("GLZ6", "2025-01-01", "2026-01-01")
    page = {
        "url": iss_http.history_url(*args, 0),
        "cached_at": "2026-02-01T00:00:00+00:00",
        "payload": {
            "history": {"columns": ["TRADEDATE"], "data": [[str(i)] for i in range(100)]},
            "history.cursor": {"columns": ["INDEX", "TOTAL", "PAGESIZE"], "data": [[0, 223, 100]]},
        },
    }
    (tmp_path / "GLZ6-2025-01-01-2026-01-01-0.json").write_text(json.dumps(page))

    def no_network(*args, **kwargs):
        pytest.fail("offline mode must not download missing pages")

    with pytest.raises(iss_http.IssHistoryError, match="missing or unverified"):
        iss_http.fetch_history(*args, cache_dir=tmp_path, cache_only=True, opener=no_network)


def test_offline_history_rejects_missing_cursor(monkeypatch, tmp_path):
    from moex_spread_lab.data.iss import iss_http

    monkeypatch.setattr(iss_http, "_cache_now", lambda: datetime(2028, 1, 1, tzinfo=UTC))
    args = ("TEST", "2025-01-01", "2026-01-01")
    page = {
        "url": iss_http.history_url(*args, 0),
        "cached_at": "2026-02-01T00:00:00+00:00",
        "payload": {"history": {"columns": ["TRADEDATE"], "data": [["2025-01-01"]]}},
    }
    (tmp_path / "TEST-2025-01-01-2026-01-01-0.json").write_text(json.dumps(page))
    with pytest.raises(iss_http.IssHistoryError, match="cursor"):
        iss_http.fetch_history(*args, cache_dir=tmp_path, cache_only=True)


def test_offline_history_rejects_wrong_cursor_index(monkeypatch, tmp_path):
    from moex_spread_lab.data.iss import iss_http

    monkeypatch.setattr(iss_http, "_cache_now", lambda: datetime(2028, 1, 1, tzinfo=UTC))
    args = ("TEST", "2025-01-01", "2026-01-01")
    page = {
        "url": iss_http.history_url(*args, 0),
        "cached_at": "2026-02-01T00:00:00+00:00",
        "payload": {
            "history": {"columns": ["TRADEDATE"], "data": [["2025-01-01"]]},
            "history.cursor": {"columns": ["INDEX", "TOTAL"], "data": [[100, 1]]},
        },
    }
    (tmp_path / "TEST-2025-01-01-2026-01-01-0.json").write_text(json.dumps(page))
    with pytest.raises(iss_http.IssHistoryError, match="cursor index"):
        iss_http.fetch_history(*args, cache_dir=tmp_path, cache_only=True)


def test_history_rejects_inconsistent_cursor_totals(tmp_path, monkeypatch):
    from moex_spread_lab.data.iss import iss_http

    monkeypatch.setattr(iss_http, "_cache_now", lambda: datetime(2028, 1, 1, tzinfo=UTC))
    args = ("TEST", "2025-01-01", "2026-01-01")
    for start, count, total in ((0, 100, 223), (100, 1, 101)):
        page = {
            "url": iss_http.history_url(*args, start),
            "cached_at": "2026-02-01T00:00:00+00:00",
            "payload": {
                "history": {"columns": ["TRADEDATE"], "data": [[str(i)] for i in range(count)]},
                "history.cursor": {"columns": ["TOTAL"], "data": [[total]]},
            },
        }
        (tmp_path / f"TEST-2025-01-01-2026-01-01-{start}.json").write_text(json.dumps(page))
    with pytest.raises(iss_http.IssHistoryError, match="cursor total changed"):
        iss_http.fetch_history(*args, cache_dir=tmp_path, cache_only=True)


def test_quarterly_cached_page_uses_current_timeframe(tmp_path):
    url = candles_url("https://iss.moex.com", "RFUD", "TEST", 4, "2026-01-01", "2026-03-31", 0)
    path = tmp_path / "TEST" / "4" / "page-000000.json"
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps(
            {
                "url": url,
                "cached_at": datetime.now(UTC).isoformat(),
                "rows": [{"begin": "2026-01-01", "timeframe": "4h"}],
            }
        )
    )

    def no_network(request, **kwargs):
        assert int(parse_qs(urlparse(request.full_url).query)["start"][0]) == 1
        return _Response(json.dumps(candles([])).encode())

    result = fetch_candle_series(
        secid="TEST",
        interval=4,
        from_date="2026-01-01",
        till_date="2026-03-31",
        cache_dir=tmp_path,
        delay_seconds=0,
        opener=no_network,
    )
    assert result["timeframe"] == "1q"
    assert result["rows"][0]["timeframe"] == "1q"


@pytest.mark.parametrize("next_page", ["repeat", "overlap", "older", "advance"])
def test_candle_pages_must_advance_past_previous_page(next_page):
    def candle(index):
        stamp = f"2026-01-01 10:{index // 60:02d}:{index % 60:02d}"
        return [1, 1, 1, 1, 1, 1, stamp, stamp]

    first = [candle(index) for index in range(500)]
    pages = {
        "repeat": first,
        "overlap": [first[-1]],
        "older": [first[100]],
        "advance": [candle(500)],
    }
    calls = []

    def opener(request, timeout):
        start = int(parse_qs(urlparse(request.full_url).query)["start"][0])
        calls.append(start)
        if len(calls) > 3:
            raise AssertionError("repeated page was not rejected")
        rows = first if start == 0 else pages[next_page] if start == 500 else []
        return _Response(json.dumps(candles(rows)).encode())

    def fetch():
        return fetch_candle_series(
            secid="TEST",
            interval=1,
            from_date="2026-01-01",
            till_date="2026-01-02",
            opener=opener,
            delay_seconds=0,
            retries=0,
        )

    if next_page == "advance":
        assert fetch()["row_count"] == 501
    else:
        with pytest.raises(IssIntakeError, match="candle pagination did not advance"):
            fetch()
    assert calls == ([0, 500, 501] if next_page == "advance" else [0, 500])


def test_candle_incomplete_read_is_retried(monkeypatch):
    monkeypatch.setattr("moex_spread_lab.data.iss.iss_candles.time.sleep", lambda _: None)
    calls = []

    class Truncated(_Response):
        def read(self):
            raise http.client.IncompleteRead(b"{", 100)

    def opener(request, timeout):
        calls.append(1)
        return Truncated(b"") if len(calls) == 1 else _Response(json.dumps(candles([])).encode())

    result = fetch_candle_series(
        secid="TEST",
        interval=60,
        from_date="2026-01-01",
        till_date="2026-01-02",
        opener=opener,
        delay_seconds=0,
        retries=3,
    )
    assert len(calls) == 2
    assert result["row_count"] == 0
    calls.clear()

    def always_truncated(request, timeout):
        calls.append(1)
        return Truncated(b"")

    with pytest.raises(IssIntakeError, match="ISS request failed") as exc:
        fetch_candle_series(
            secid="TEST",
            interval=60,
            from_date="2026-01-01",
            till_date="2026-01-02",
            opener=always_truncated,
            delay_seconds=0,
            retries=3,
        )
    assert isinstance(exc.value.__cause__, http.client.IncompleteRead)
    assert len(calls) == 4


def test_history_incomplete_read_retries_and_exhaustion(monkeypatch):
    monkeypatch.setattr("moex_spread_lab.data.iss.iss_http.time.sleep", lambda _: None)
    calls = []

    class Truncated(_Response):
        def read(self):
            raise http.client.IncompleteRead(b"{", 100)

    def opener(request, timeout):
        calls.append(1)
        return Truncated(b"") if len(calls) == 1 else _Response(b"{}")

    assert fetch_history_json("https://example.test", opener=opener)[0] == {}
    assert len(calls) == 2
    calls.clear()

    def always_truncated(request, timeout):
        calls.append(1)
        return Truncated(b"")

    with pytest.raises(IssHistoryError, match="history request failed") as exc:
        fetch_history_json("https://example.test", opener=always_truncated)
    assert isinstance(exc.value.__cause__, http.client.IncompleteRead)
    assert len(calls) == 4


def block(columns, data):
    return {"columns": columns.split(), "data": data}


def payload():
    return {
        "securities": block(
            "SECID ASSETCODE LASTDELDATE",
            [["CNYRUBF", "CNYRUBTOM", "2100-01-01"], ["CRZ6", "CNY", "2026-12-17"]],
        ),
        "marketdata": block(
            "SECID BOARDID BID OFFER LAST SETTLEPRICE",
            [
                ["CNYRUBF", "RFUD", 12.12, 12.121, 12.121, 12.125],
                ["CRZ6", "RFUD", 12.30, 12.302, 12.301, 12.306],
            ],
        ),
    }


def snapshot(data):
    return normalize_iss_intake(
        data,
        url="https://iss.moex.com/test",
        received_at="2026-10-27T06:00:00+00:00",
        raw_sha256="raw-hash",
    )


def candles(data):
    return {"candles": block("open close high low value volume begin end", data)}


@pytest.mark.parametrize(
    ("bid", "ask", "expected"),
    [
        (0, 0, "missing_quote"),
        (71.1, 0, "missing_quote"),
        (0, 71.1, "missing_quote"),
        (None, 5, "missing_quote"),
        (5, -1, "missing_quote"),
        ("5", 6, "missing_quote"),
        (True, 6, "missing_quote"),
        (float("nan"), 6, "missing_quote"),
        (5, float("inf"), "missing_quote"),
        (5, 4, "crossed_quote"),
        (5, 5, "two_sided_quote"),
        (5, 6, "two_sided_quote"),
        (10**400, 10**401, "two_sided_quote"),
    ],
)
def test_quote_quality_requires_positive_finite_numeric_sides(bid, ask, expected):
    assert _quote_quality(bid, ask) == expected


def test_zero_quotes_are_missing_in_summary_and_block_candidate():
    data = payload()
    data["marketdata"]["data"][0][2:4] = [0, 0]
    result = snapshot(data)
    assert result["quote_quality_summary"]["missing_quote"] == 1
    assert result["candidate"]["status"] == "not_admitted"


@pytest.mark.parametrize(
    ("leg", "field", "value"),
    [
        ("CNYRUBF", "asset_code", "SBER"),
        ("CRZ6", "asset_code", "GAZR"),
        ("CNYRUBF", "source_vintage", "historical"),
        ("CRZ6", "source_vintage", "historical"),
        ("CNYRUBF", "quote_quality", "missing_quote"),
        ("CRZ6", "quote_quality", "crossed_quote"),
    ],
)
def test_candidate_rejects_invalid_pair(leg, field, value):
    instruments = snapshot(payload())["instruments"]
    next(item for item in instruments if item["secid"] == leg)[field] = value
    result = _candidate_status(instruments, "CNYRUBF", "CRZ6")
    assert result["status"] == "not_admitted"
    assert any("historical executable bid/ask" in reason for reason in result["reasons"])


def test_candidate_admission_preserves_caveat_and_rejects_missing_leg():
    instruments = snapshot(payload())["instruments"]
    accepted = _candidate_status(instruments, "CNYRUBF", "CRZ6")
    assert accepted["status"] == "conditionally_admitted_analytical_only"
    assert accepted["execution_status"] == "blocked_historical_quote_evidence"
    assert any("historical executable bid/ask" in reason for reason in accepted["reasons"])
    assert _candidate_status(instruments, "CNYRUBF", "MISSING")["status"] == "not_admitted"


def test_candidate_status_does_not_parse_reason_text(monkeypatch):
    instruments = snapshot(payload())["instruments"]
    monkeypatch.setattr(catalog, "_evaluate_candidate_pair", lambda *_: (["rewritten"], [], False))
    assert _candidate_status(instruments, "CNYRUBF", "CRZ6")["status"] == "not_admitted"
    monkeypatch.setattr(
        catalog, "_evaluate_candidate_pair", lambda *_: (["invalid or missing caveat"], [], True)
    )
    assert (
        _candidate_status(instruments, "CNYRUBF", "CRZ6")["status"]
        == "conditionally_admitted_analytical_only"
    )


class IssIntakeTests(unittest.TestCase):
    def test_retired_research_commands_fail_clearly(self):
        for function in (
            analyze_candle_pair,
            fetch_candle_coverage,
            write_timeframe_inventory,
        ):
            with (
                self.subTest(function=function.__name__),
                self.assertRaisesRegex(IssIntakeError, "has been retired"),
            ):
                function()

    def test_candle_rows_use_close_as_explicit_price_proxy(self):
        result = normalize_candles(
            candles(
                [[12.0, 12.1, 12.2, 11.9, 0, 10, "2026-10-01 10:00:00", "2026-10-01 10:09:59"]]
            ),
            secid="CRZ6",
            interval=10,
            url="https://iss.moex.com/test/candles",
            received_at="2026-10-27T06:00:00+00:00",
            raw_sha256="candle-hash",
        )
        self.assertEqual(result[0]["price_proxy"], 12.1)
        self.assertEqual(result[0]["price_proxy_kind"], "candle_close")

    def test_candle_invalid_numeric_values_are_rejected(self):
        for index in range(6):
            for value in ("bad", True, float("nan"), float("inf")):
                row = [1, 1, 1, 1, 1, 1, "begin", "end"]
                row[index] = value
                with (
                    self.subTest(index=index, value=value),
                    self.assertRaisesRegex(IssIntakeError, "invalid candle"),
                ):
                    normalize_candles(
                        candles([row]),
                        secid="TEST",
                        interval=1,
                        url="u",
                        received_at="t",
                        raw_sha256="h",
                    )

    def test_candle_pagination_fetches_pages_and_deduplicates(self):
        calls = []

        def opener(request, timeout):
            query = parse_qs(urlparse(request.full_url).query)
            start = int(query["start"][0])
            calls.append(start)
            rows = (
                []
                if start >= 500
                else [
                    [
                        12.0,
                        12.1,
                        12.2,
                        11.9,
                        0,
                        10,
                        f"2026-10-01 10:{index:02d}:00",
                        f"2026-10-01 10:{index:02d}:59",
                    ]
                    for index in range(500)
                ]
            )
            return _Response(json.dumps(candles(rows)).encode())

        with tempfile.TemporaryDirectory() as directory:
            result = fetch_candle_series(
                secid="CRZ6",
                interval=10,
                from_date="2026-10-01",
                till_date="2026-10-02",
                cache_dir=Path(directory),
                delay_seconds=0,
                opener=opener,
            )
        self.assertEqual(calls, [0, 500])
        self.assertEqual(result["row_count"], 500)
        self.assertEqual(result["page_count"], 2)

    def test_current_snapshot_keeps_price_roles_separate(self):
        result = snapshot(payload())
        near = next(item for item in result["instruments"] if item["secid"] == "CNYRUBF")
        self.assertEqual(near["settlement"], 12.125)
        self.assertEqual(near["last_trade"], 12.121)
        self.assertEqual(near["last_trade_close"], None)
        self.assertEqual(near["analytical_close"], None)
        self.assertEqual(near["live_mark"], None)
        self.assertEqual(result["admission_status"], "conditionally_admitted_analytical_only")

    def test_candidate_blockers_are_explicit(self):
        result = snapshot(payload())
        reasons = result["candidate"]["reasons"]
        self.assertTrue(any("executable bid/ask" in reason for reason in reasons))
        self.assertEqual(
            result["source"]["rights_status"], "accepted_project_assumption_personal_use"
        )
        self.assertTrue(result["candidate"]["assumptions"])

    def test_normalized_output_is_json_serializable(self):
        result = snapshot(payload())
        json.dumps(result)

    def test_crossed_quote_is_flagged_without_dropping_catalog(self):
        broken = payload()
        broken["marketdata"]["data"][0][2:4] = [12.13, 12.12]
        result = snapshot(broken)
        near = next(item for item in result["instruments"] if item["secid"] == "CNYRUBF")
        self.assertEqual(near["quote_quality"], "crossed_quote")
        self.assertEqual(result["instrument_count"], 2)


class _Response:
    """Minimal urllib-style response double for the ISS fetcher."""

    def __init__(self, body: bytes, *, status: int = 200, content_type: str = "application/json"):
        self._body = body
        self.status = status
        self.headers = {"Content-Type": content_type}

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> _Response:
        return self

    def __exit__(self, *args: object) -> bool:
        return False


class IssHttpContractTests(unittest.TestCase):
    """Row and fetcher contracts for ISS HTTP."""

    def test_rows_maps_columns_to_dicts(self):
        block = {"columns": ["SECID", "BID"], "data": [["CNYRUBF", 12.5], ["CRZ6", None]]}
        self.assertEqual(
            rows(block, "marketdata"),
            [{"SECID": "CNYRUBF", "BID": 12.5}, {"SECID": "CRZ6", "BID": None}],
        )
        self.assertEqual(rows({"columns": ["SECID"], "data": []}, "securities"), [])

    def test_rows_rejects_malformed_blocks_and_row_width(self):
        malformed = [
            None,
            [],
            "block",
            3,
            {},
            {"columns": ["SECID"]},
            {"data": []},
            {"columns": "SECID", "data": []},
            {"columns": [], "data": "rows"},
        ]
        for block in malformed:
            with self.subTest(block=block), self.assertRaises(IssIntakeError) as ctx:
                rows(block, "securities")
            self.assertEqual(str(ctx.exception), "ISS block is malformed: securities")
        widths = [
            ({"columns": ["SECID"], "data": [["a", "b"]]}, "securities[0]"),
            ({"columns": ["SECID", "BID"], "data": [["a"]]}, "securities[0]"),
            ({"columns": ["SECID"], "data": [["a"], "row"]}, "securities[1]"),
            ({"columns": ["SECID"], "data": [["a"], ["b"], ["c", "d"]]}, "securities[2]"),
        ]
        for block, where in widths:
            with self.subTest(block=block), self.assertRaises(IssIntakeError) as ctx:
                rows(block, "securities")
            self.assertEqual(str(ctx.exception), f"ISS row has invalid width: {where}")

    def test_fetch_json_with_raw_returns_digest_and_raw_body(self):
        body = json.dumps({"securities": {"columns": ["SECID"], "data": [["CNYRUBF"]]}}).encode()
        calls = []

        def opener(request, timeout=None):
            calls.append((request, timeout))
            return _Response(body)

        payload, received_at, raw_sha256, raw = fetch_json_with_raw(
            "https://iss.moex.com/iss.json", timeout=3.5, opener=opener, probe="coverage"
        )
        self.assertEqual(payload, {"securities": {"columns": ["SECID"], "data": [["CNYRUBF"]]}})
        self.assertEqual(raw, body)
        self.assertEqual(raw_sha256, hashlib.sha256(body).hexdigest())
        self.assertIsInstance(received_at, str)
        self.assertEqual(calls[0][1], 3.5)
        self.assertEqual(calls[0][0].get_header("Accept"), "application/json")

    def test_fetch_json_with_raw_rejects_http_content_and_network_failures(self):
        def opener_returning(response):
            def opener(request, timeout=None):
                return response

            return opener

        def opener_raising(request, timeout=None):
            raise OSError("network down")

        cases = [
            (opener_returning(_Response(b"{}", status=500)), "ISS request returned HTTP 500"),
            (
                opener_returning(_Response(b"<html>denied</html>", content_type="text/html")),
                "ISS response is not JSON; possible access/error page",
            ),
            (opener_returning(_Response(b"not-json")), "ISS response is not valid UTF-8 JSON"),
            (opener_returning(_Response(b"[1, 2]")), "ISS JSON root is not an object"),
            (opener_raising, "ISS request failed: network down"),
        ]
        for opener, message in cases:
            with self.subTest(message=message), self.assertRaises(IssIntakeError) as ctx:
                fetch_json_with_raw("https://iss.moex.com/iss.json", timeout=3.5, opener=opener)
            self.assertEqual(str(ctx.exception), message)

    def test_url_builders_keep_the_documented_query_contract(self):
        from moex_spread_lab.data.iss import iss_http

        self.assertEqual(
            iss_http.url("https://iss.moex.com/", "RFUD"),
            "https://iss.moex.com/iss/engines/futures/markets/forts/boards/RFUD/securities.json"
            "?iss.meta=off&iss.only=securities,marketdata"
            f"&securities.columns={','.join(iss_http.SECURITY_FIELDS)}"
            f"&marketdata.columns={','.join(iss_http.MARKETDATA_FIELDS)}",
        )
        self.assertEqual(
            iss_http.candles_url(
                "https://iss.moex.com", "RFUD", "CNYRUBF", 60, "2026-01-01", "2026-01-31", 500
            ),
            "https://iss.moex.com/iss/engines/futures/markets/forts/boards/RFUD"
            "/securities/CNYRUBF/candles.json?iss.meta=off&interval=60&from=2026-01-01"
            "&till=2026-01-31&start=500",
        )


class IssHistoryContractTests(unittest.TestCase):
    def test_history_decoder_rejects_short_long_and_non_list_rows(self):
        from moex_spread_lab.data.iss.catalog import _history_rows
        from moex_spread_lab.data.iss.iss_http import IssHistoryStructureError

        columns = ["TRADEDATE", "CLOSE"]
        self.assertEqual(
            _history_rows({"columns": columns, "data": [["2026-01-01", 1]]}, "history"),
            [{"TRADEDATE": "2026-01-01", "CLOSE": 1}],
        )
        for index, bad in enumerate((["2026-01-01"], "bad", ["2026-01-02", 2, 3])):
            data = [["2026-01-03", 3]] * index + [bad]
            with self.assertRaisesRegex(
                IssHistoryStructureError, rf"invalid width: history\[{index}\]"
            ):
                _history_rows({"columns": columns, "data": data}, "history")
        with self.assertRaisesRegex(IssHistoryStructureError, "ISS block is malformed"):
            _history_rows({}, "history")

    def test_history_pagination_cache_deduplication_and_empty(self):
        from moex_spread_lab.data.iss.catalog import fetch_history

        calls = []

        def opener(url, timeout):
            start = int(parse_qs(urlparse(url).query)["start"][0])
            calls.append(start)
            data = (
                [[f"2026-01-{i:03}", i] for i in range(100)]
                if start == 0
                else [["2026-01-099", 99], ["2026-02-01", 1]]
            )
            return _Response(
                json.dumps(
                    {
                        "history": {"columns": ["TRADEDATE", "CLOSE"], "data": data},
                        "history.cursor": {"columns": ["TOTAL"], "data": [[102]]},
                    }
                ).encode()
            )

        with tempfile.TemporaryDirectory() as directory:
            kwargs = {"cache_dir": Path(directory), "opener": opener, "delay_seconds": 0}
            first = fetch_history("TEST", "2026-01-01", "2026-02-01", **kwargs)
            second = fetch_history("TEST", "2026-01-01", "2026-02-01", **kwargs)
        self.assertEqual(calls, [0, 100])
        self.assertEqual(first["rows"], second["rows"])
        self.assertEqual(first["source"], second["source"])
        self.assertEqual(
            first["page_cache"],
            [{"start": 0, "source": "network"}, {"start": 100, "source": "network"}],
        )
        self.assertEqual(
            second["page_cache"],
            [{"start": 0, "source": "cache"}, {"start": 100, "source": "cache"}],
        )
        self.assertEqual(first["page_count"], 2)
        self.assertEqual(first["row_count"], 101)
        self.assertEqual(first["rows"][99]["CLOSE"], 99)

        def empty(url, timeout):
            return _Response(
                b'{"history":{"columns":["TRADEDATE"],"data":[]},"history.cursor":{"columns":["TOTAL"],"data":[[0]]}}'
            )

        self.assertEqual(
            fetch_history("TEST", "a", "b", opener=empty, delay_seconds=0, allow_empty=True)[
                "rows"
            ],
            [],
        )

    def test_conflicting_duplicate_history_date_is_rejected(self):
        from moex_spread_lab.data.iss.catalog import fetch_history
        from moex_spread_lab.data.iss.iss_http import IssHistoryStructureError

        columns = ["TRADEDATE", "SECID", "BOARDID", "CLOSE"]
        for duplicate_board, duplicate_close in (("RFUD", 999), ("OTHER", 99)):

            def opener(url, timeout, board=duplicate_board, close=duplicate_close):
                start = int(parse_qs(urlparse(url).query)["start"][0])
                data = (
                    [[f"2026-01-{i:03}", "TEST", "RFUD", i] for i in range(100)]
                    if start == 0
                    else [
                        ["2026-01-099", "TEST", board, close],
                        ["2026-02-01", "TEST", "RFUD", 1],
                    ]
                )
                return _Response(
                    json.dumps(
                        {
                            "history": {"columns": columns, "data": data},
                            "history.cursor": {"columns": ["TOTAL"], "data": [[102]]},
                        }
                    ).encode()
                )

            with (
                self.subTest(board=duplicate_board, close=duplicate_close),
                self.assertRaisesRegex(
                    IssHistoryStructureError,
                    "conflicting duplicate EOD history date for TEST: 2026-01-099",
                ),
            ):
                fetch_history(
                    "TEST",
                    "2026-01-01",
                    "2026-02-01",
                    opener=opener,
                    delay_seconds=0,
                )

    def test_history_errors_use_caller_error_type(self):
        from moex_spread_lab.core.w0 import W0Error
        from moex_spread_lab.data.iss.catalog import _fetch_history_json, fetch_history

        class CustomError(W0Error):
            pass

        def opener(url, timeout):
            return _Response(b"[]")

        with self.assertRaisesRegex(CustomError, "history response is not an object"):
            _fetch_history_json("test", opener=opener, error=CustomError)
        with self.assertRaisesRegex(CustomError, "invalid history arguments"):
            fetch_history("", "a", "b", error=CustomError)


if __name__ == "__main__":
    unittest.main()


def test_retired_data_compatibility_paths_are_absent():
    module = "moex_spread_lab.data.lake.data_lake"
    with pytest.raises(ModuleNotFoundError) as exc:
        importlib.import_module(module)
    assert exc.value.name == module
    for name in ("moex_spread_lab.data.iss", "moex_spread_lab.data.iss.catalog"):
        assert not hasattr(importlib.import_module(name), "_history_url")
