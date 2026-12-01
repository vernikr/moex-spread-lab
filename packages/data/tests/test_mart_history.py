from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from moex_spread_lab.data.iss import iss_http
from moex_spread_lab.data.lake.bar_types import DataLakeError
from moex_spread_lab.data.lake.mart_history import history_tables


def _page(path, *, cached_at="2026-11-28T12:00:00+00:00", rows=None):
    page = {
        "url": iss_http.history_url("TEST", "2026-01-01", "2026-01-02", 0),
        "cached_at": cached_at,
        "raw_response_sha256": "a" * 64,
        "payload": {
            "history": {
                "columns": ["TRADEDATE", "SECID", "CLOSE", "VOLUME"],
                "data": rows if rows is not None else [["2026-01-02", "TEST", 12.5, 42]],
            }
        },
    }
    path.write_text(json.dumps(page))
    return page


def test_history_tables_preserve_page_order_rows_and_eligibility(tmp_path, monkeypatch):
    now = datetime(2026, 11, 28, 12, tzinfo=UTC)
    monkeypatch.setattr(iss_http, "_cache_now", lambda: now)
    directory = tmp_path / "data" / "spread-history-cache"
    directory.mkdir(parents=True)
    first = _page(
        directory / "a.json",
        rows=[["2026-01-02", "TEST", 12.5, 42], ["2026-01-03", "TEST", None, 0]],
    )
    _page(directory / "b.json", cached_at="2026-11-29T12:00:00+00:00")
    pages, rows = history_tables(tmp_path, [directory])
    pages, rows = pages.to_pylist(), rows.to_pylist()
    assert [page["eligible"] for page in pages] == [True, False]
    assert [page["row_count"] for page in pages] == [2, 0]
    assert pages[0]["columns"] == first["payload"]["history"]["columns"]
    assert [[row[key] for key in pages[0]["columns"]] for row in rows] == first["payload"][
        "history"
    ]["data"]
    assert [row["row_index"] for row in rows] == [0, 1]


def test_history_tables_reject_malformed_rows(tmp_path):
    _page(tmp_path / "bad.json", rows=[["short"]])
    with pytest.raises(DataLakeError, match="invalid ISS history table"):
        history_tables(tmp_path, [tmp_path])


def test_history_tables_reject_non_integral_volume(tmp_path):
    _page(tmp_path / "bad.json", rows=[["2026-01-02", "TEST", 1.0, 1.5]])
    with pytest.raises(DataLakeError, match="VOLUME"):
        history_tables(tmp_path, [tmp_path])


def test_history_tables_preserve_source_cursor_without_inventing_it(tmp_path):
    path = tmp_path / "page.json"
    page = _page(path)
    pages, _ = history_tables(tmp_path, [tmp_path])
    assert pages.to_pylist()[0]["cursor_total"] is None
    page["payload"]["history.cursor"] = {"columns": ["INDEX", "TOTAL"], "data": [[0, 101]]}
    path.write_text(json.dumps(page))
    pages, _ = history_tables(tmp_path, [tmp_path])
    assert pages.to_pylist()[0]["cursor_total"] == 101
    assert pages.to_pylist()[0]["cursor_index"] == 0
