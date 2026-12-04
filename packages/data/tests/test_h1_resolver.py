"""Tests for the single H1 source resolver, candles/1h alignment."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from moex_spread_lab.data.lake.bar_types import resolve_h1_source
from moex_spread_lab.data.lake.market_store import MarketDataStore
from moex_spread_lab.data.retention.data_inventory import _PREFIX_POLICIES


def _write_h1(path: Path, secid: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "schema_version": "iss-candles.v1",
                "secid": secid,
                "interval": 60,
                "timeframe": "1h",
                "rows": [
                    {
                        "begin": "2026-06-01 10:00:00",
                        "end": "2026-06-01 10:59:59",
                        "open": 100.0,
                        "close": 101.0,
                        "volume": 200,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )


@pytest.mark.parametrize(
    ("rel_dir", "expected_source"),
    [
        ("data/w1/candles-screen", "candles_screen"),
        ("data/w1/candles", "candles"),
        ("data/w1/candles/1h", "candles_1h"),
    ],
)
def test_resolve_h1_source_finds_all_known_locations(
    tmp_path: Path, rel_dir: str, expected_source: str
) -> None:
    secid = "SiM6"
    target = tmp_path / rel_dir / f"{secid}_1h.json"
    _write_h1(target, secid)

    path, prov = resolve_h1_source(tmp_path, secid)
    assert path == target.resolve()
    assert prov["source"] == expected_source
    assert prov["code"] == "ok"
    assert prov["found_at"] == f"{rel_dir}/{secid}_1h.json"
    assert len(prov["expected_paths"]) == 3


def test_resolve_h1_source_missing_returns_no_local_file(tmp_path: Path) -> None:
    path, prov = resolve_h1_source(tmp_path, "SiM6")
    assert path is None
    assert prov["code"] == "no_local_file"
    assert prov["found_at"] is None
    assert len(prov["expected_paths"]) == 3


def test_source_priority_and_nested_hourly_inventory(tmp_path: Path) -> None:
    assert any("w1/candles/1h" in str(p) for p in _PREFIX_POLICIES)
    sources = [
        tmp_path / f"data/w1/{folder}/SiM6_1h.json"
        for folder in ("candles-screen", "candles", "candles/1h")
    ]
    for path in sources:
        _write_h1(path, "SiM6")
    store = MarketDataStore(tmp_path)
    for path in sources:
        assert store.select_h1("SiM6") == path
        assert store.source_available(path)
        path.unlink()
    assert not store.source_available(sources[0])


def test_h1_mirror_is_mutable_and_cached_reads_follow_replacement(tmp_path: Path) -> None:
    from moex_spread_lab.data.lake.bar_types import DataLakeError
    from moex_spread_lab.data.lake.parquet_store import ParquetBarStore

    path = tmp_path / "data/w1/candles-screen/SiM6_1h.json"
    _write_h1(path, "SiM6")
    mirror = ParquetBarStore(tmp_path)
    record = mirror.import_legacy(path)
    reader = MarketDataStore(tmp_path)
    assert reader.read(path).backend == "parquet"
    payload = json.loads(path.read_text())
    payload["rows"][0]["close"] = 105.0
    before = path.stat().st_mtime_ns
    path.write_text(json.dumps(payload))
    # The read cache is keyed by (mtime_ns, size) by design; a same-size rewrite inside one
    # coarse filesystem timestamp tick is indistinguishable, so make the edit observable.
    os.utime(path, ns=(before + 1_000_000, before + 1_000_000))
    assert reader.read(path).backend == "legacy_json"
    assert reader.read(path).rows[0]["close"] == 105.0
    with pytest.raises(DataLakeError, match="SHA-256"):
        mirror.verify_legacy(path)
    mirror.import_legacy(path, replace=True)
    assert reader.read(path).backend == "parquet"
    assert reader.read(path).rows[0]["close"] == 105.0
    assert mirror.compact(force=True)["status"] == "compacted"
    assert mirror.verify_all()["status"] == "verified"
    (tmp_path / record["bars_path"]).write_bytes(b"damaged")
    assert mirror.verify_all()["status"] == "failed"
