from __future__ import annotations

import json

import pytest

from moex_spread_lab.data.lake.bar_types import DataLakeError
from moex_spread_lab.data.lake.refresh_publication import publish_inputs, publish_mart
from test_mart_builder import _fixture


def test_mart_publication_is_idempotent_and_failure_keeps_generation(tmp_path):
    _fixture(tmp_path)
    mart = publish_mart(tmp_path)
    link = tmp_path / "data/mart"
    assert link.is_symlink()
    assert link.readlink().as_posix() == "w1/mart"
    identity = (tmp_path / "data/w1").stat().st_ino
    assert publish_mart(tmp_path)["mart_sha256"] == mart["mart_sha256"]
    assert (tmp_path / "data/w1").stat().st_ino == identity
    before = (link / "mart-manifest.json").read_bytes()
    (tmp_path / "data/benchmark/lqdt-lineage.json").write_text("broken")
    with pytest.raises(DataLakeError):
        publish_mart(tmp_path)
    assert (link / "mart-manifest.json").read_bytes() == before
    assert (tmp_path / "data/w1").stat().st_ino == identity


def test_refresh_switches_mart_with_candles(tmp_path):
    _fixture(tmp_path)
    old = publish_mart(tmp_path)
    rel = "data/w1/candles/NEAR_1d.json"
    path = tmp_path / rel
    updated = json.loads(path.read_text())
    updated["rows"][0]["close"] = 12
    options = {
        "registry": [{"pair_id": "NEAR/FAR", "near": "NEAR", "far": "FAR"}],
        "timeframes": ["1d"],
        "as_of": "2026-01-02",
    }
    applied, unchanged, _, digest = publish_inputs(
        tmp_path, {rel: json.dumps(updated).encode()}, options
    )
    assert applied and not unchanged
    new = json.loads((tmp_path / "data/mart/mart-manifest.json").read_text())
    assert new["mart_sha256"] != old["mart_sha256"]
    assert new["inputs_manifest_sha256"] == digest
    assert json.loads(path.read_text())["rows"][0]["close"] == 12


def test_market_store_tracks_generation_without_legacy_hashes(tmp_path, monkeypatch):
    from moex_spread_lab.data.lake import market_store

    _fixture(tmp_path)
    publish_mart(tmp_path)
    path = tmp_path / "data/w1/candles/NEAR_1d.json"
    store = market_store.MarketDataStore(tmp_path)
    monkeypatch.setattr(market_store, "sha256_file", lambda *_: pytest.fail("legacy rehash"))
    assert store.source_available(path)
    assert store.read(path).rows[0]["close"] == 10
    updated = json.loads(path.read_text())
    updated["rows"][0]["close"] = 12
    options = {
        "registry": [{"pair_id": "NEAR/FAR", "near": "NEAR", "far": "FAR"}],
        "timeframes": ["1d"],
        "as_of": "2026-01-02",
    }
    publish_inputs(
        tmp_path, {"data/w1/candles/NEAR_1d.json": json.dumps(updated).encode()}, options
    )
    assert store.read(path).rows[0]["close"] == 12
