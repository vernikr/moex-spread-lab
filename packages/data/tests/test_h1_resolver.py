"""Tests for the single H1 source resolver, seal desync, and candles/1h alignment."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from moex_spread_lab.data.lake.bar_types import DataLakeError, resolve_h1_source
from moex_spread_lab.data.lake.h1_migration import GROUPS, _source_files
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
                "rows": [
                    {
                        "begin": "2026-06-01 10:00:00",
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


def test_seal_desynchronisation_raises_datalake_error_not_no_local_file(tmp_path: Path) -> None:
    seal_path = tmp_path / "data-lake/h1-seal.json"
    seal_path.parent.mkdir(parents=True, exist_ok=True)
    seal_path.write_text("{}", encoding="utf-8")

    with pytest.raises(DataLakeError):
        resolve_h1_source(tmp_path, "SiM6")

    store = MarketDataStore(tmp_path)
    with pytest.raises(DataLakeError):
        store.source_available(tmp_path / "data/w1/candles/SiM6_1h.json")


def test_h1_migration_and_data_inventory_support_candles_1h(tmp_path: Path) -> None:
    assert "candles/1h" in GROUPS
    assert any("w1/candles/1h" in str(p) for p in _PREFIX_POLICIES)

    target = tmp_path / "data/w1/candles/1h/SiM6_1h.json"
    _write_h1(target, "SiM6")
    found = list(_source_files(tmp_path))
    assert ("candles/1h", target) in found
