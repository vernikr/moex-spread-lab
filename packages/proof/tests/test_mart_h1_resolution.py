"""Hourly resolution uses one verified generation, including cached absences."""

import pytest

from moex_spread_lab.data import MarketDataStore
from moex_spread_lab.data.lake.mart_reader import MartReader
from moex_spread_lab.strategies.calendar import h1_candles
from test_windows_catalog_store import _setup_published_workspace


@pytest.mark.parametrize(
    "available,expected",
    [
        ((), None),
        (("data/w1/candles/1h",), "data/w1/candles/1h"),
        (("data/w1/candles", "data/w1/candles/1h"), "data/w1/candles"),
        (("data/w1/candles-screen", "data/w1/candles"), "data/w1/candles-screen"),
    ],
)
def test_reader_resolution_preserves_priority_and_diagnostics(
    tmp_path, monkeypatch, available, expected
):
    _setup_published_workspace(tmp_path)
    reader = MartReader(tmp_path)
    monkeypatch.setattr(reader, "has_path", lambda path: path.parent.as_posix() in available)
    result, diagnostic = reader.resolve_h1("TEST")
    assert result == (tmp_path / expected / "TEST_1h.json" if expected else None)
    assert diagnostic["found_at"] == (f"{expected}/TEST_1h.json" if expected else None)
    assert diagnostic["code"] == ("ok" if expected else "no_local_file")
    assert diagnostic["expected_paths"] == [
        f"data/w1/{folder}/TEST_1h.json" for folder in ("candles-screen", "candles", "candles/1h")
    ]
    store = MarketDataStore(tmp_path)
    monkeypatch.setattr(store, "_mart_reader", lambda: reader)
    assert store.resolve_h1("TEST") == (result, diagnostic)


def test_mart_hourly_read_does_not_reacquire_store_reader(tmp_path, monkeypatch):
    _setup_published_workspace(tmp_path)
    store = MarketDataStore(tmp_path)
    monkeypatch.setattr(store, "resolve_h1", lambda *_: pytest.fail("duplicate reader acquisition"))
    cache = {}
    result, reason = h1_candles.read_h1_candles(tmp_path, store, "SRH3", cache, set(), offline=True)
    assert reason is None and result and result["rows"]


def test_cached_absence_revalidates_and_preserves_fetch_diagnostics(tmp_path, monkeypatch):
    _setup_published_workspace(tmp_path)
    store = MarketDataStore(tmp_path)
    calls = []
    original = MartReader.resolve_h1

    def tracked(self, secid):
        calls.append(secid)
        return original(self, secid)

    monkeypatch.setattr(MartReader, "resolve_h1", tracked)
    cache = {}
    for allow_fetch in (True, False, True, False):
        result, reason = h1_candles.read_h1_candles(
            tmp_path, store, "MISSING", cache, set(), allow_fetch=allow_fetch, offline=True
        )
        assert result is None
        assert reason == ("no_local_h1_file" if allow_fetch else "no_local_file")
    assert calls == ["MISSING"]
    (tmp_path / "data/mart/candles.parquet").write_bytes(b"corrupt")
    assert h1_candles.read_h1_candles(tmp_path, store, "MISSING", cache, set(), offline=True) == (
        None,
        "invalid_data",
    )


def test_new_generation_invalidates_cached_absence(tmp_path):
    import json

    from moex_spread_lab.data.lake.refresh_publication import publish_mart

    _setup_published_workspace(tmp_path)
    store = MarketDataStore(tmp_path)
    cache = {}
    assert (
        h1_candles.read_h1_candles(tmp_path, store, "ADDED", cache, set(), offline=True)[0] is None
    )
    old_key = cache["ADDED"][0]
    source, _ = store.resolve_h1("SRH3")
    payload = json.loads(source.read_text())
    payload["secid"] = "ADDED"
    source.with_name("ADDED_1h.json").write_text(json.dumps(payload))
    publish_mart(tmp_path)
    result, reason = h1_candles.read_h1_candles(
        tmp_path, store, "ADDED", cache, set(), offline=True
    )
    assert reason is None and result and result["rows"]
    assert cache["ADDED"][0] != old_key
