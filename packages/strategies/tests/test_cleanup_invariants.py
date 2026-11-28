"""Cleanup invariants enforced after WP1-WP5 (#378 / #383)."""

from __future__ import annotations

from pathlib import Path

from moex_spread_lab.data.lake.bar_types import resolve_h1_source
from moex_spread_lab.data.lake.market_store import MarketDataStore
from moex_spread_lab.strategies import pair_data
from moex_spread_lab.strategies.pair_screener import inputs as screener_inputs
from moex_spread_lab.strategies.pair_screener.catalog import PAIRS, catalog


def test_single_offline_only_owner() -> None:
    assert callable(pair_data._offline_only)
    assert not hasattr(screener_inputs, "_offline_only")


def test_screener_inputs_has_no_dead_history_attribute() -> None:
    assert not hasattr(screener_inputs.ScreenerInputs, "history")


def test_single_h1_resolver_used_by_market_store(tmp_path: Path) -> None:
    store = MarketDataStore(tmp_path)
    path_a, prov_a = store.resolve_h1("SiM6")
    path_b, prov_b = resolve_h1_source(tmp_path, "SiM6")
    assert path_a == path_b
    assert prov_a == prov_b


def test_reason_codes_survive_catalog_without_filenames(tmp_path: Path) -> None:
    pair = PAIRS[0]
    inputs = screener_inputs.ScreenerInputs(tmp_path)
    h1_entry = catalog(inputs, registry=(pair,), timeframe="1h")["pairs"][0]
    assert h1_entry["data_diagnostics"]["code"] == "h1_outside_known_paths"
    for text in h1_entry["data_reasons"].values():
        assert ".json" not in text

    seal_path = tmp_path / "data-lake/h1-seal.json"
    seal_path.parent.mkdir(parents=True, exist_ok=True)
    seal_path.write_text("{}", encoding="utf-8")
    seal_entry = catalog(inputs, registry=(pair,), timeframe="1h")["pairs"][0]
    assert seal_entry["data_diagnostics"]["code"] == "seal_mismatch"
    for text in seal_entry["data_reasons"].values():
        assert ".json" not in text
