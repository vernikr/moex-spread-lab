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


def test_market_store_wraps_reads_in_shared_generation_lock(tmp_path, monkeypatch):
    from contextlib import contextmanager

    from moex_spread_lab.data.lake import market_store

    source = tmp_path / "source.json"
    source.write_text("{}")
    calls = []
    marker = {"read": True}

    @contextmanager
    def observe_lock(root, *, exclusive=False):
        calls.append((root, exclusive))
        yield

    store = market_store.MarketDataStore(tmp_path)
    monkeypatch.setattr(market_store, "dataset_lock", observe_lock)
    monkeypatch.setattr(store, "_mart_reader", lambda: None)
    monkeypatch.setattr(store, "_read_source", lambda *_args: marker)

    assert store.read(source) == marker
    assert calls == [(tmp_path, False)]


def _refresh_options():
    return {
        "registry": [{"pair_id": "NEAR/FAR", "near": "NEAR", "far": "FAR"}],
        "timeframes": ["1d"],
        "as_of": "2026-01-02",
    }


def test_unchanged_refresh_hashes_sources_and_tables_without_copy_or_build(tmp_path, monkeypatch):
    from moex_spread_lab.data.lake import refresh_publication as publication

    monkeypatch.setitem(universe.HISTORY_WINDOWS, "NEAR/FAR", ("2026-01-01", "2026-01-02"))
    _fixture(tmp_path)
    files = _verified_files(tmp_path, {})
    assert publish_inputs(tmp_path, files, _refresh_options())[0]
    identity = (tmp_path / "data/w1").stat().st_ino

    def forbidden(*args, **kwargs):
        pytest.fail("unchanged refresh must not copy or rebuild")

    monkeypatch.setattr(publication, "_copy_inputs", forbidden)
    monkeypatch.setattr(publication, "_candidate_mart", forbidden)
    events = []
    result = publish_inputs(tmp_path, files, _refresh_options(), progress=events.append)
    assert result[:2] == (False, True)
    assert (tmp_path / "data/w1").stat().st_ino == identity
    assert {e["stage"] for e in events} == {"verify_active", "compare_sources"}
    assert all(e["phase_seconds"] >= 0 for e in events if "phase_seconds" in e)


@pytest.mark.parametrize(
    "rel",
    [
        "data/w1/candles/NEAR_1d.json",
        "data/w1/inputs-manifest.json",
        "data/w1/current-intake.json",
        "data/benchmark/lqdt-lineage.json",
        "data/w1/history/spread-history-cache/extra.json",
    ],
)
def test_source_changes_never_use_fast_path(tmp_path, monkeypatch, rel):
    from moex_spread_lab.data.lake import refresh_publication as publication

    monkeypatch.setitem(universe.HISTORY_WINDOWS, "NEAR/FAR", ("2026-01-01", "2026-01-02"))
    _fixture(tmp_path)
    files = _verified_files(tmp_path, {})
    publish_inputs(tmp_path, files, _refresh_options())
    old = (tmp_path / "data/w1/mart/mart-manifest.json").read_bytes()
    path = tmp_path / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("broken")

    # Even non-required/extra files are bound; a repair or full validation is required.
    def stop(*args, **kwargs):
        raise DataLakeError("full validation reached")

    monkeypatch.setattr(publication, "_refresh_candidate", stop)
    with pytest.raises(DataLakeError, match="full validation reached"):
        publish_inputs(tmp_path, files, _refresh_options())
    assert (tmp_path / "data/w1/mart/mart-manifest.json").read_bytes() == old


def test_corrupt_mart_cannot_take_unchanged_fast_path(tmp_path, monkeypatch):
    monkeypatch.setitem(universe.HISTORY_WINDOWS, "NEAR/FAR", ("2026-01-01", "2026-01-02"))
    _fixture(tmp_path)
    files = _verified_files(tmp_path, {})
    publish_inputs(tmp_path, files, _refresh_options())
    (tmp_path / "data/w1/mart/candles.parquet").write_bytes(b"broken")
    with pytest.raises(DataLakeError, match="invalid data mart"):
        publish_inputs(tmp_path, files, _refresh_options())


def test_new_refresh_plan_cannot_take_unchanged_fast_path(tmp_path, monkeypatch):
    from moex_spread_lab.data.lake import refresh_publication as publication

    monkeypatch.setitem(universe.HISTORY_WINDOWS, "NEAR/FAR", ("2026-01-01", "2026-01-02"))
    _fixture(tmp_path)
    files = _verified_files(tmp_path, {})
    publish_inputs(tmp_path, files, _refresh_options())

    def stop(*args, **kwargs):
        raise DataLakeError("changed plan revalidated")

    monkeypatch.setattr(publication, "_refresh_candidate", stop)
    with pytest.raises(DataLakeError, match="changed plan revalidated"):
        publish_inputs(tmp_path, files, {**_refresh_options(), "as_of": "2026-01-03"})


def test_candidate_inputs_are_hard_links_and_replaced_files_never_leak(tmp_path, monkeypatch):
    """#466: unchanged inputs link into the candidate; new bytes replace, never write through."""
    from moex_spread_lab.data.lake import refresh_publication as publication

    monkeypatch.setitem(universe.HISTORY_WINDOWS, "NEAR/FAR", ("2026-01-01", "2026-01-02"))
    _fixture(tmp_path)
    publish_mart(tmp_path)
    near, far = (tmp_path / f"data/w1/candles/{s}_1d.json" for s in ("NEAR", "FAR"))
    original = near.read_bytes()
    candidate = tmp_path / "candidate"
    publication._copy_inputs(tmp_path, candidate)
    assert (candidate / "data/w1/candles/FAR_1d.json").stat().st_ino == far.stat().st_ino
    assert not (candidate / "data/w1/mart").exists()

    updated = json.loads(original)
    updated["rows"][0]["close"] = 12
    rel = "data/w1/candles/NEAR_1d.json"

    def refuse(*_args):
        raise OSError("activation refused")

    monkeypatch.setattr(publication, "_activate", refuse)
    with pytest.raises(OSError, match="activation refused"):
        publish_inputs(
            tmp_path,
            _verified_files(tmp_path, {rel: json.dumps(updated).encode()}),
            _refresh_options(),
        )
    assert near.read_bytes() == original  # the live link was never written through


def test_copy_inputs_falls_back_to_copies_across_filesystems(tmp_path, monkeypatch):
    from moex_spread_lab.data.lake import refresh_publication as publication

    _fixture(tmp_path)

    def cross_device(*_args):
        raise OSError(18, "Invalid cross-device link")

    monkeypatch.setattr(publication.os, "link", cross_device)
    publication._copy_inputs(tmp_path, tmp_path / "candidate")
    source = tmp_path / "data/w1/candles/FAR_1d.json"
    copied = tmp_path / "candidate/data/w1/candles/FAR_1d.json"
    assert copied.read_bytes() == source.read_bytes()
    assert copied.stat().st_ino != source.stat().st_ino


def test_file_digests_hash_each_source_once_and_rehash_any_change(tmp_path, monkeypatch):
    """#466: one memo per run; a rewrite is re-hashed even with its mtime restored."""
    import os
    import time

    from moex_spread_lab.data.lake import mart_sources

    _fixture(tmp_path)
    hashed: list[str] = []
    real = mart_sources.sha256_file
    monkeypatch.setattr(mart_sources, "sha256_file", lambda p: hashed.append(str(p)) or real(p))
    monkeypatch.setattr(mart_sources, "DIGEST_RACY_WINDOW_NS", -(10**12))  # fixture is fresh
    publish_mart(tmp_path)  # start + end fingerprints of the candidate share one memo
    assert hashed and len(hashed) == len(set(hashed))

    # Real window: a file written moments ago is never memoized (racy-clean rule).
    monkeypatch.setattr(mart_sources, "DIGEST_RACY_WINDOW_NS", 10**12)
    digests = mart_sources.FileDigests()
    path = tmp_path / "data/w1/candles/NEAR_1d.json"
    before = digests.sha256(path)
    assert digests.sha256(path) == before and not digests._known
    stat = path.stat()
    path.write_bytes(path.read_bytes().replace(b'"close": 10', b'"close": 11'))
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    assert path.stat().st_size == stat.st_size
    assert digests.sha256(path) != before

    # Old enough to memoize: an in-place rewrite still changes ctime, hence the key.
    monkeypatch.setattr(mart_sources, "DIGEST_RACY_WINDOW_NS", -(10**12))
    digests = mart_sources.FileDigests()
    first = digests.sha256(path)
    time.sleep(0.05)
    path.write_bytes(path.read_bytes().replace(b'"close": 11', b'"close": 12'))
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    assert digests.sha256(path) != first
