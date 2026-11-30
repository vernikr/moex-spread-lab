from __future__ import annotations

import json

import pytest

from moex_spread_lab.data.lake.bar_types import DataLakeError
from moex_spread_lab.data.lake.legacy_series import LegacyJsonBarStore
from moex_spread_lab.data.lake.mart_candles import candle_series, candle_table


def _write(path, rows):
    path.write_text(
        json.dumps(
            {
                "schema_version": "iss-candles.v1",
                "secid": "TEST",
                "interval": 60,
                "timeframe": "1h",
                "rows": rows,
            }
        )
    )


def test_candle_rows_preserve_sparse_fields_and_provenance(tmp_path):
    path = tmp_path / "TEST_1h.json"
    _write(
        path,
        [
            {
                "begin": "2026-01-01 10:00:00",
                "end": "2026-01-01 11:00:00",
                "close": 1.5,
                "volume": 123,
                "source": {"url": "https://example.test"},
            },
            {
                "begin": "2026-01-01 11:00:00",
                "end": "2026-01-01 12:00:00",
                "close": 2,
                "volume": None,
                "source": None,
                "price_proxy": "2",
                "price_proxy_kind": "candle_close",
            },
        ],
    )
    expected = LegacyJsonBarStore().read(path)
    records, table = candle_table(tmp_path, [path])
    result = candle_series(tmp_path, records[0], table.to_pylist(), "digest")
    assert result.rows == expected.rows
    assert result.metadata == expected.metadata
    assert result.source_sha256 == expected.source_sha256


def test_candle_table_rejects_corrupt_volume_and_order(tmp_path):
    path = tmp_path / "TEST_1h.json"
    _write(path, [{"begin": "a", "end": "b", "close": 1, "volume": 1.5}])
    with pytest.raises(DataLakeError, match="volume"):
        candle_table(tmp_path, [path])
    _write(path, [{"begin": "b", "end": "c", "close": 1}, {"begin": "a", "end": "b", "close": 2}])
    with pytest.raises(DataLakeError, match="unordered"):
        candle_table(tmp_path, [path])


def test_candle_table_rejects_wrong_identity_and_price_proxy(tmp_path):
    path = tmp_path / "TEST_1h.json"
    _write(path, [{"begin": "a", "end": "b", "close": 1, "secid": "OTHER"}])
    with pytest.raises(DataLakeError, match="identity"):
        candle_table(tmp_path, [path])
    _write(path, [{"begin": "a", "end": "b", "close": 1, "price_proxy": 2}])
    with pytest.raises(DataLakeError, match="price proxy"):
        candle_table(tmp_path, [path])
