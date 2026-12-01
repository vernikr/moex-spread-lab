from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from moex_spread_lab.data.iss import iss_http
from moex_spread_lab.data.lake.bar_types import DataLakeError
from moex_spread_lab.data.lake.inputs_manifest import build_inputs_manifest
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


def test_projection_matches_full_row_filtering(tmp_path):
    """Projected reads must equal full-row filtering, including sparse keys."""
    _fixture(tmp_path)
    candle = tmp_path / "data/w1/candles/NEAR_1d.json"
    candle.write_text(
        json.dumps(
            {
                "schema_version": "iss-candles.v1",
                "secid": "NEAR",
                "timeframe": "1d",
                "interval": 24,
                "rows": [
                    {
                        "begin": "2026-01-01 00:00:00",
                        "end": "2026-01-01 23:59:59",
                        "open": 9,
                        "close": 10,
                        "volume": 5,
                    },
                    {
                        "begin": "2026-01-02 00:00:00",
                        "end": "2026-01-02 23:59:59",
                        "close": 11,
                        "volume": 6,
                    },
                    {
                        "begin": "2026-01-03 00:00:00",
                        "end": "2026-01-03 23:59:59",
                        "close": 12,
                        "volume": 7,
                        "price_proxy": "12",
                        "price_proxy_kind": "candle_close",
                    },
                    {
                        "begin": "2026-01-04 00:00:00",
                        "end": "2026-01-04 23:59:59",
                        "close": 13,
                        "volume": 8,
                        "source": {
                            "url": "u",
                            "received_at": "r",
                            "raw_response_sha256": "a" * 64,
                        },
                    },
                ],
            }
        )
    )
    pair = {"pair_id": "NEAR/FAR", "near": "NEAR", "far": "FAR"}
    manifest = build_inputs_manifest(
        tmp_path, registry=[pair], timeframes=["1d"], as_of="2026-01-04"
    )
    (tmp_path / "data/w1/inputs-manifest.json").write_text(json.dumps(manifest))
    build_mart(tmp_path, tmp_path / "data/mart")
    reader = MartReader(tmp_path)
    source = tmp_path / "data/w1/candles/NEAR_1d.json"
    full = reader.read(source)
    assert [sorted(row) for row in full.rows] == [
        ["begin", "close", "end", "open", "volume"],
        ["begin", "close", "end", "volume"],
        ["begin", "close", "end", "price_proxy", "price_proxy_kind", "volume"],
        ["begin", "close", "end", "source", "volume"],
    ]
    assert full.rows[2]["price_proxy"] == "12"
    assert full.rows[3]["source"] == {
        "url": "u",
        "received_at": "r",
        "raw_response_sha256": "a" * 64,
    }
    for requested in (
        (),
        ("begin", "close"),
        ("begin", "open", "close", "volume", "price_proxy_kind"),
        ("price_proxy",),
        ("source", "begin"),
        ("begin", "source", "price_proxy", "price_proxy_kind"),
        ("series", "begin"),
        ("begin", "begin"),
    ):
        projected = reader.read(source, columns=requested)
        expected = tuple(
            {
                **{k: row[k] for k in requested if k in row},
                **(
                    {"price_proxy_kind": row["price_proxy_kind"]}
                    if "price_proxy_kind" in row
                    else {}
                ),
            }
            for row in full.rows
        )
        assert projected.rows == expected, requested
        assert projected.cache_key == (*full.cache_key, tuple(requested))
