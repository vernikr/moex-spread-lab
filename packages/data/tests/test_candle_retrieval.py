"""Retrieval exhaustion is not a claim about trading sessions or source bar gaps."""

import io
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import ClassVar
from urllib.parse import parse_qs, urlparse

import pytest

from moex_spread_lab.data.iss.iss_candles import fetch_candle_series
from moex_spread_lab.data.iss.iss_http import IssIntakeError


class Response(io.BytesIO):
    headers: ClassVar = {"Content-Type": "application/json"}
    status = 200


def response(stamps):
    rows = [[1, 1, 1, 1, 0, 1, stamp, stamp] for stamp in stamps]
    return Response(
        json.dumps(
            {
                "candles": {
                    "columns": ["open", "close", "high", "low", "value", "volume", "begin", "end"],
                    "data": rows,
                }
            }
        ).encode()
    )


def fetch(opener, **kwargs):
    return fetch_candle_series(
        secid="CRU3",
        interval=60,
        from_date="2022-11-01",
        till_date="2022-12-06",
        delay_seconds=0,
        retries=0,
        opener=opener,
        **kwargs,
    )


def test_short_pages_continue_at_actual_offset_until_empty():
    calls = []
    pages = {0: ["2022-11-16 14:00:00"], 1: ["2022-11-29 20:00:00"], 2: []}

    def opener(request, timeout):
        start = int(parse_qs(urlparse(request.full_url).query)["start"][0])
        calls.append(start)
        return response(pages[start])

    result = fetch(opener)
    assert calls == [0, 1, 2]
    assert result["row_count"] == 2
    assert result["retrieval"] == {
        "schema_version": "iss-candle-retrieval.v1",
        "status": "exhausted",
        "termination": "empty_page",
        "terminal_start": 2,
        "gap_explanation": "not_assessed",
    }


@pytest.mark.parametrize("limit", [1, 2])
def test_page_limit_never_returns_successful_partial_series(limit):
    def opener(request, timeout):
        start = int(parse_qs(urlparse(request.full_url).query)["start"][0])
        return response([f"2022-11-16 {14 + start}:00:00"])

    with pytest.raises(IssIntakeError, match="retrieval incomplete: page limit"):
        fetch(opener, max_pages=limit)


def test_empty_first_page_is_exhausted_not_an_explained_calendar():
    result = fetch(lambda request, timeout: response([]), max_pages=1)
    assert result["retrieval"]["status"] == "exhausted"
    assert result["retrieval"]["gap_explanation"] == "not_assessed"
    assert result["row_count"] == 0


@pytest.mark.parametrize("limit", [0, -1])
def test_invalid_page_limit_rejected_before_network(limit):
    def opener(request, timeout):
        pytest.fail("invalid limit must not access the network")

    with pytest.raises(IssIntakeError, match="invalid candle"):
        fetch(opener, max_pages=limit)


def test_old_short_cached_page_requires_terminal_query(tmp_path):
    calls = []

    def opener(request, timeout):
        start = int(parse_qs(urlparse(request.full_url).query)["start"][0])
        calls.append(start)
        return response(["2022-11-16 14:00:00"] if start == 0 else [])

    fetch(opener, cache_dir=tmp_path)
    terminal = next(p for p in tmp_path.rglob("*.json") if json.loads(p.read_text())["start"] == 1)
    terminal.unlink()
    calls.clear()
    result = fetch(opener, cache_dir=tmp_path)
    assert calls == [1]
    assert result["retrieval"]["termination"] == "empty_page"


def test_failure_on_terminal_query_does_not_return_partial_result():
    def opener(request, timeout):
        start = int(parse_qs(urlparse(request.full_url).query)["start"][0])
        if start:
            raise OSError("interrupted terminal query")
        return response(["2022-11-16 14:00:00"])

    with pytest.raises(IssIntakeError, match="interrupted terminal query"):
        fetch(opener)


def candles(data):
    return {
        "candles": {
            "columns": ["open", "close", "high", "low", "value", "volume", "begin", "end"],
            "data": data,
        }
    }


def test_candle_cache_keeps_distinct_date_chunks_and_reuses_them(tmp_path):
    calls = []

    def opener(request, timeout):
        calls.append(request.full_url)
        row = [1, 1, 1, 1, 1, 1, "2026-01-01 01:00:00", "2026-01-01 01:59:59"]
        return Response(
            json.dumps(
                candles(
                    [] if int(parse_qs(urlparse(request.full_url).query)["start"][0]) else [row]
                )
            ).encode()
        )

    def run(chunk):
        return fetch_candle_series(
            secid="X",
            interval=60,
            from_date=chunk[0],
            till_date=chunk[1],
            opener=opener,
            delay_seconds=0,
            cache_dir=tmp_path,
        )

    chunks = [("2026-01-01", "2026-03-31"), ("2026-04-01", "2026-06-30")]
    for chunk in chunks:
        run(chunk)
    assert len(calls) == 4
    for chunk in chunks:
        run(chunk)
    assert len(calls) == 4
    assert len(list(tmp_path.rglob("*.json"))) == 4


def test_concurrent_same_url_cache_writes_are_atomic(tmp_path, monkeypatch):
    from moex_spread_lab.data.iss import iss_http

    original_replace = iss_http.os.replace
    replacement_reads = []

    def replace(src, dst):
        data = json.loads(Path(src).read_text())
        replacement_reads.append(data["url"])
        original_replace(src, dst)

    monkeypatch.setattr(iss_http.os, "replace", replace)

    def opener(request, timeout):
        row = [1, 1, 1, 1, 1, 1, "2026-01-01 01:00:00", "2026-01-01 01:59:59"]
        return Response(
            json.dumps(
                candles(
                    [] if int(parse_qs(urlparse(request.full_url).query)["start"][0]) else [row]
                )
            ).encode()
        )

    def run(_):
        return fetch_candle_series(
            secid="X",
            interval=60,
            from_date="2026-01-01",
            till_date="2026-03-31",
            opener=opener,
            delay_seconds=0,
            cache_dir=tmp_path,
        )

    with ThreadPoolExecutor(max_workers=4) as executor:
        results = list(executor.map(run, range(12)))
    assert all(r["row_count"] == 1 for r in results)
    pages = list(tmp_path.rglob("*.json"))
    assert len(pages) == 2
    assert replacement_reads
    assert all(json.loads(p.read_text())["url"] in replacement_reads for p in pages)
    assert not list(tmp_path.rglob("*.tmp"))
