from __future__ import annotations

import json

import pytest

from candle_evidence_fixtures import with_inventory
from moex_spread_lab.data import universe
from moex_spread_lab.data.lake.bar_types import DataLakeError
from moex_spread_lab.data.lake.refresh_publication import publish_inputs, publish_mart
from test_mart_builder import _fixture


def _verified_files(root, files):
    return {
        path.relative_to(root).as_posix(): with_inventory(
            files.get(path.relative_to(root).as_posix(), path.read_bytes())
        )
        for path in (root / "data/w1/candles").glob("*.json")
    }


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


def test_refresh_switches_mart_with_candles(tmp_path, monkeypatch):
    monkeypatch.setitem(universe.HISTORY_WINDOWS, "NEAR/FAR", ("2026-01-01", "2026-01-02"))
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
        tmp_path, _verified_files(tmp_path, {rel: json.dumps(updated).encode()}), options
    )
    assert applied and not unchanged
    new = json.loads((tmp_path / "data/mart/mart-manifest.json").read_text())
    assert new["mart_sha256"] != old["mart_sha256"]
    assert new["inputs_manifest_sha256"] == digest
    assert json.loads(path.read_text())["rows"][0]["close"] == 12


def test_market_store_tracks_generation_without_legacy_hashes(tmp_path, monkeypatch):
    monkeypatch.setitem(universe.HISTORY_WINDOWS, "NEAR/FAR", ("2026-01-01", "2026-01-02"))
    from moex_spread_lab.data.lake import market_store

    _fixture(tmp_path)
    publish_mart(tmp_path)
    path = tmp_path / "data/w1/candles/NEAR_1d.json"
    store = market_store.MarketDataStore(tmp_path)
    monkeypatch.setattr(market_store, "sha256_file", lambda *_: pytest.fail("legacy rehash"))
    assert store.source_available(path)
    assert store.source_available(tmp_path / "data/benchmark/lqdt-lineage.json")
    assert store.source_available(tmp_path / "data/w1/current-intake.json")
    assert store.read(path).rows[0]["close"] == 10
    updated = json.loads(path.read_text())
    updated["rows"][0]["close"] = 12
    options = {
        "registry": [{"pair_id": "NEAR/FAR", "near": "NEAR", "far": "FAR"}],
        "timeframes": ["1d"],
        "as_of": "2026-01-02",
    }
    publish_inputs(
        tmp_path,
        _verified_files(tmp_path, {"data/w1/candles/NEAR_1d.json": json.dumps(updated).encode()}),
        options,
    )
    assert store.read(path).rows[0]["close"] == 12


def test_build_mart_cli_is_offline(tmp_path, monkeypatch, capsys):
    import argparse
    import socket

    from moex_spread_lab.data import cli

    _fixture(tmp_path)
    monkeypatch.setenv("MOEX_OFFLINE_ONLY", "1")
    monkeypatch.setattr(socket, "socket", lambda *_args, **_kwargs: pytest.fail("network access"))
    parser = argparse.ArgumentParser()
    cli.register(parser.add_subparsers(dest="command", required=True))
    assert cli.run(parser.parse_args(["build-mart", "--root", str(tmp_path)])) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["schema_version"] == "msl.data-mart.v1"
    assert len(output["mart_sha256"]) == 64
    assert (tmp_path / "data/mart/mart-manifest.json").is_file()


def test_refresh_rejects_corrupt_benchmark_without_mutating_active_inputs(tmp_path):
    _fixture(tmp_path)
    publish_mart(tmp_path)
    rel = "data/w1/candles/NEAR_1d.json"
    path = tmp_path / rel
    old_candle = path.read_bytes()
    old_mart = (tmp_path / "data/mart/mart-manifest.json").read_bytes()
    replacement = json.loads(old_candle)
    replacement["rows"][0]["close"] = 50
    (tmp_path / "data/benchmark/lqdt-lineage.json").write_text("bad")
    options = {
        "registry": [{"pair_id": "NEAR/FAR", "near": "NEAR", "far": "FAR"}],
        "timeframes": ["1d"],
        "as_of": "2026-01-02",
    }
    with pytest.raises(DataLakeError):
        publish_inputs(tmp_path, {rel: json.dumps(replacement).encode()}, options)
    assert path.read_bytes() == old_candle
    assert (tmp_path / "data/mart/mart-manifest.json").read_bytes() == old_mart


def test_nested_dataset_reader_does_not_reacquire_and_upgrade_fails(tmp_path, monkeypatch):
    from moex_spread_lab.data.lake import io

    calls = []
    real = io.fcntl.flock
    monkeypatch.setattr(io.fcntl, "flock", lambda fd, mode: calls.append(mode) or real(fd, mode))
    with io.dataset_lock(tmp_path):
        with io.dataset_lock(tmp_path):
            assert calls == [io.fcntl.LOCK_SH]
        with (
            pytest.raises(RuntimeError, match="upgrade"),
            io.dataset_lock(tmp_path, exclusive=True),
        ):
            pass
    assert calls == [io.fcntl.LOCK_SH, io.fcntl.LOCK_UN]


def test_market_store_revalidates_table_changes_even_if_mtime_is_restored(tmp_path):
    import os

    from moex_spread_lab.data.lake.market_store import MarketDataStore

    _fixture(tmp_path)
    publish_mart(tmp_path)
    source = tmp_path / "data/w1/candles/NEAR_1d.json"
    store = MarketDataStore(tmp_path)
    assert store.read(source).rows[0]["close"] == 10
    table = tmp_path / "data/mart/candles.parquet"
    stat = table.stat()
    contents = bytearray(table.read_bytes())
    contents[len(contents) // 2] ^= 1
    table.write_bytes(contents)
    os.utime(table, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    with pytest.raises(DataLakeError, match="invalid mart table hash"):
        store.read(source)


def test_market_store_rejects_incomplete_mart_instead_of_fallback(tmp_path):
    from moex_spread_lab.data.lake.market_store import MarketDataStore

    _fixture(tmp_path)
    (tmp_path / "data/mart").mkdir()
    with pytest.raises(DataLakeError, match="incomplete"):
        MarketDataStore(tmp_path).read(tmp_path / "data/w1/candles/NEAR_1d.json")
