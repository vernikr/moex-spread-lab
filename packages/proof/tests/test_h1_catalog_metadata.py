"""Catalogs retain canonical H1 validation without retaining full observation dictionaries."""

import pytest

from moex_spread_lab.data.lake.bar_types import DataLakeError
from moex_spread_lab.strategies.calendar import calendar_spreads, h1_windows
from test_windows_catalog_store import _setup_published_workspace


def _catalog_calls(tmp_path, monkeypatch):
    _setup_published_workspace(tmp_path)
    calls = []
    original = calendar_spreads.build_intraday_window

    def tracked(*args, **kwargs):
        calls.append((args, kwargs))
        return original(*args, **kwargs)

    monkeypatch.setattr(calendar_spreads, "build_intraday_window", tracked)
    calendar = calendar_spreads.CalendarData(tmp_path)
    catalog = calendar.catalog(timeframe="1h")
    assert calls and catalog["assets"]
    assert all(kw["metadata_only"] for _, kw in calls)
    return calendar, catalog, calls, original


def test_metadata_matches_full_windows_without_building_row_dictionaries(tmp_path, monkeypatch):
    calendar, catalog, calls, build = _catalog_calls(tmp_path, monkeypatch)
    modes = set()
    for args, _ in calls[:]:
        full = build(*args)
        with monkeypatch.context() as local:
            local.setattr(
                h1_windows,
                "_build_single_h1_row",
                lambda *_: pytest.fail("full row construction in catalog"),
            )
            metadata = build(*args, metadata_only=True)
        if full is None:
            assert metadata is None
            continue
        modes.add(full["price_source"])
        assert metadata == {key: value for key, value in full.items() if key != "rows"}
        assert "rows" not in metadata
        assert full["observations"] == len(full["rows"])
    assert "synthetic_leg_proxy" in modes
    assert all("rows" not in w for windows in calendar._h1_windows.values() for w in windows)
    selected = catalog["assets"][0]
    window = calendar.window(selected["asset"], selected["windows"][0]["pair"], "1h")
    assert window["rows"] and len(window["rows"][0]) == len(h1_windows._H1_ROW_KEYS)
    assert calendar.catalog(timeframe="1h") == catalog


def test_metadata_retains_missing_benchmark_and_margin_validation(tmp_path, monkeypatch):
    _, _, calls, build = _catalog_calls(tmp_path, monkeypatch)
    args, _ = calls[0]
    missing_benchmark = {**args[2], "benchmark_dates": []}
    for mode in (False, True):
        assert build(args[0], args[1], missing_benchmark, args[3], metadata_only=mode) is None

    def invalid_margin(*_):
        raise ValueError("invalid margin inputs")

    monkeypatch.setattr(h1_windows, "pair_margin", invalid_margin)
    for mode in (False, True):
        with pytest.raises(ValueError, match="invalid margin inputs"):
            build(*args, metadata_only=mode)


def test_cached_catalog_metadata_does_not_hide_corrupt_generation(tmp_path, monkeypatch):
    calendar, _, _, _ = _catalog_calls(tmp_path, monkeypatch)
    (tmp_path / "data/mart/candles.parquet").write_bytes(b"corrupt")
    with pytest.raises(DataLakeError):
        calendar.catalog(timeframe="1h")


def test_native_catalog_metadata_matches_full_window(tmp_path, monkeypatch):
    _, _, calls, build = _catalog_calls(tmp_path, monkeypatch)
    args, _ = calls[0]
    near, far, _, _ = args[3]
    native_rows = {
        stamp: {"close": far["rows"][stamp]["close"] - row["close"], "open": 1.0, "volume": 100}
        for stamp, row in near["rows"].items()
        if stamp in far["rows"]
    }
    sources = near, far, {"rows": native_rows, "sha256": "a" * 64}, None
    full = build(args[0], args[1], args[2], sources)
    metadata = build(args[0], args[1], args[2], sources, metadata_only=True)
    assert full and full["price_source"] == "native_h1_spread"
    assert metadata == {key: value for key, value in full.items() if key != "rows"}
