from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from moex_spread_lab.data.iss import iss_http
from moex_spread_lab.data.lake.bar_types import DataLakeError
from moex_spread_lab.data.lake.legacy_series import LegacyJsonBarStore
from moex_spread_lab.data.lake.mart_builder import build_mart
from moex_spread_lab.data.lake.mart_reader import MartReader
from test_mart_builder import _fixture


def test_reader_parity_and_no_source_reads_after_open(tmp_path, monkeypatch):
    _fixture(tmp_path)
    now = datetime(2026, 11, 28, 12, tzinfo=UTC)
    monkeypatch.setattr(iss_http, "_cache_now", lambda: now)
    page = tmp_path / "data/spread-history-cache/page.json"
    page.write_text(
        json.dumps(
            {
                "cached_at": now.isoformat(),
                "url": iss_http.history_url("NEAR", "2026-01-01", "2026-01-02", 0),
                "payload": {
                    "history": {
                        "columns": ["TRADEDATE", "CLOSE", "VOLUME"],
                        "data": [["2026-01-01", 11, 15]],
                    }
                },
            }
        )
    )
    source = tmp_path / "data/w1/candles/NEAR_1d.json"
    expected = LegacyJsonBarStore().read(source)
    dest = tmp_path / "data/mart"
    build_mart(tmp_path, dest)
    reader = MartReader(tmp_path)
    source.unlink()
    page.unlink()
    assert reader.read(source).rows == expected.rows
    assert reader.read(source).cache_key != reader.read(source, columns=["begin"]).cache_key
    assert reader.read(source, columns=["begin", "close"]).rows == tuple(
        {k: row[k] for k in ("begin", "close")} for row in expected.rows
    )
    assert reader.history_rows("data/spread-history-cache/page.json") == [
        {"TRADEDATE": "2026-01-01", "CLOSE": 11, "VOLUME": 15}
    ]
    assert reader.benchmark_marks() == (["2026-01-01"], {"2026-01-01": 1.1})
    assert {row["secid"] for row in reader.contracts()} == {"NEAR", "FAR"}
    with pytest.raises(DataLakeError, match="not registered"):
        reader.read(tmp_path / "missing.json")


def test_reader_rejects_corrupt_generation(tmp_path):
    _fixture(tmp_path)
    dest = tmp_path / "data/mart"
    build_mart(tmp_path, dest)
    (dest / "history.parquet").write_bytes(b"bad")
    with pytest.raises(DataLakeError):
        MartReader(tmp_path)


def test_contract_table_preserves_late_nested_fields():
    from moex_spread_lab.data.lake.mart_builder import _table
    from moex_spread_lab.data.lake.mart_reader import _restore_contract

    terms = [
        {"secid": "A", "tick_size": 1.0},
        {
            "secid": "B",
            "tick_size": 0.1,
            "tick_size_source": {"basis": "fallback", "source": {"url": "x"}},
        },
        {
            "secid": "C",
            "tick_size": 0.1,
            "tick_size_source": {"basis": "history", "source": {"sha": None}},
        },
    ]
    assert [_restore_contract(row) for row in _table(terms).to_pylist()] == terms


def test_benchmark_rows_are_from_the_verified_snapshot(tmp_path):
    _fixture(tmp_path)
    build_mart(tmp_path, tmp_path / "data/mart")
    reader = MartReader(tmp_path)
    expected = reader.benchmark_rows()
    (tmp_path / "data/mart/benchmark.parquet").write_bytes(b"corrupt")
    assert reader.benchmark_rows() == expected
    with pytest.raises(DataLakeError):
        MartReader(tmp_path)
