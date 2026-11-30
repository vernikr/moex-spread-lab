from __future__ import annotations

import json

import pytest

from moex_spread_lab.data.lake.bar_types import DataLakeError
from moex_spread_lab.data.lake.inputs_manifest import build_inputs_manifest
from moex_spread_lab.data.lake.io import atomic_write_json
from moex_spread_lab.data.lake.mart_builder import build_mart
from moex_spread_lab.data.lake.mart_manifest import verify_mart


def _fixture(root):
    w1 = root / "data/w1"
    candles = w1 / "candles"
    candles.mkdir(parents=True)
    instruments = []
    for secid in ("NEAR", "FAR"):
        instruments.append(
            {
                "secid": secid,
                "lot_size": 1,
                "tick_size": 0.1,
                "tick_value": 1,
                "source_vintage": "fixture",
            }
        )
        atomic_write_json(
            candles / f"{secid}_1d.json",
            {
                "schema_version": "iss-candles.v1",
                "secid": secid,
                "timeframe": "1d",
                "interval": 24,
                "rows": [
                    {
                        "begin": "2026-01-01 00:00:00",
                        "end": "2026-01-01 23:59:59",
                        "close": 10,
                        "volume": 5,
                    },
                    {
                        "begin": "2026-01-02 00:00:00",
                        "end": "2026-01-02 23:59:59",
                        "close": 11,
                        "volume": 6,
                    },
                ],
            },
        )
    atomic_write_json(w1 / "current-intake.json", {"instruments": instruments})
    atomic_write_json(w1 / "historical-contracts.json", {"instruments": []})
    pair = {"pair_id": "NEAR/FAR", "near": "NEAR", "far": "FAR"}
    manifest = build_inputs_manifest(root, registry=[pair], timeframes=["1d"], as_of="2026-01-02")
    atomic_write_json(w1 / "inputs-manifest.json", manifest)
    for name in ("spread-history-cache", "carry-history-cache", "carry-screen-history-cache"):
        (root / "data" / name).mkdir()
    benchmark = root / "data/benchmark/lqdt-lineage.json"
    benchmark.parent.mkdir()
    atomic_write_json(
        benchmark,
        {
            "schema_version": "lqdt-lineage.v1",
            "rows": [
                {
                    "date": "2026-01-01",
                    "price": 1.1,
                    "source_kind": "observed",
                    "source_ticker": "LQDT",
                }
            ],
        },
    )


def test_mart_build_is_reproducible_and_detects_corruption(tmp_path):
    _fixture(tmp_path)
    one = build_mart(tmp_path, tmp_path / "one")
    two = build_mart(tmp_path, tmp_path / "two")
    assert one == two
    assert verify_mart(tmp_path / "one") == one
    (tmp_path / "one/candles.parquet").write_bytes(b"corrupt")
    with pytest.raises(DataLakeError, match="table hash"):
        verify_mart(tmp_path / "one")


def test_mart_builder_rejects_changed_source(tmp_path):
    _fixture(tmp_path)
    candle = tmp_path / "data/w1/candles/NEAR_1d.json"
    data = json.loads(candle.read_text())
    data["rows"][0]["close"] = 15
    candle.write_text(json.dumps(data))
    with pytest.raises(DataLakeError, match="digest differs"):
        build_mart(tmp_path, tmp_path / "mart")
    assert not (tmp_path / "mart").exists()


def test_mart_builder_rejects_missing_history_directory(tmp_path):
    _fixture(tmp_path)
    (tmp_path / "data/carry-history-cache").rmdir()
    with pytest.raises(DataLakeError, match="missing history"):
        build_mart(tmp_path, tmp_path / "mart")
    assert not (tmp_path / "mart").exists()


def test_mart_builder_rejects_corrupt_history_page(tmp_path):
    _fixture(tmp_path)
    (tmp_path / "data/spread-history-cache/bad.json").write_text("broken")
    with pytest.raises(DataLakeError, match="history cache"):
        build_mart(tmp_path, tmp_path / "mart")
    assert not (tmp_path / "mart").exists()
