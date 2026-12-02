"""Temporary FX boundary clips inputs before positions, signals or financial state exist."""

from types import SimpleNamespace

import pytest

from moex_spread_lab.core.history_support import (
    FX_PERPETUALS,
    FX_SUPPORTED_FROM,
    UNSUPPORTED_REASON,
    require_supported_days,
    support_metadata,
    support_range,
)
from moex_spread_lab.core.w0 import W0Error
from moex_spread_lab.strategies.funding_carry.proof_funding import (
    HISTORY_WINDOWS,
    FundingWindow,
    ProofFunding,
)
from moex_spread_lab.strategies.funding_carry.timeline import FundingTimeline


@pytest.mark.parametrize("secid", sorted(FX_PERPETUALS))
def test_boundary_is_inclusive_and_does_not_invent_rates(secid):
    dates = ["2022-12-02", FX_SUPPORTED_FROM, "2022-12-06"]
    info = support_metadata(secid, dates)
    assert info["effective_from"] == FX_SUPPORTED_FROM
    assert info["excluded_dates"] == 1
    assert info["requested_from"] == dates[0]
    assert info["initial_position"] == "flat"
    assert support_range(secid, dates[0], dates[0])["effective_from"] is None
    with pytest.raises(W0Error, match=UNSUPPORTED_REASON):
        require_supported_days(secid, dates)
    book = FundingTimeline(secid, {dates[1]: 0, dates[2]: 0.1}, dates)
    with pytest.raises(W0Error, match=UNSUPPORTED_REASON):
        FundingWindow(book, dates)
    assert FundingWindow(book, dates[1:]).resolve().rates == {dates[1]: 0, dates[2]: 0.1}


def test_other_instruments_are_unchanged():
    assert support_metadata("GLDRUBF", ["2022-01-01"]) == {}
    assert support_range("CRU3", "2022-01-01", "2023-09-21") == {}
    require_supported_days("GLDRUBF", ["2022-01-01"])


@pytest.mark.parametrize("pair_id", ["CNYRUBF/CRM4", "CNYRUBF/CRU3"])
@pytest.mark.parametrize("mode", ["crossing", "excluded", "modern_missing", "insufficient"])
def test_funding_coverage_uses_supported_suffix_without_relaxing_missing_data(
    tmp_path, monkeypatch, pair_id, mode
):
    days = ["2022-12-02", FX_SUPPORTED_FROM, "2022-12-06"]
    if mode == "excluded":
        days = days[:1]
    elif mode == "insufficient":
        days = days[:2]
    monkeypatch.setitem(HISTORY_WINDOWS, pair_id, (days[0], days[-1]))
    far = pair_id.split("/")[1]
    pair = {
        "pair_id": pair_id,
        "near": "CNYRUBF",
        "far": far,
        "family": "perpetual_quarterly_same_asset",
    }
    inputs = SimpleNamespace(
        root=tmp_path,
        history_cache=lambda _: tmp_path,
        bars=lambda *a, **kw: SimpleNamespace(rows=[{"begin": d} for d in days]),
    )

    def history(inp, pid, secid):
        return {
            "rows": [
                {
                    "TRADEDATE": d,
                    "SETTLEPRICE": 10,
                    "SWAPRATE": None if d < FX_SUPPORTED_FROM or mode == "modern_missing" else 0.1,
                }
                for d in days
            ]
        }

    funding = ProofFunding(inputs, history_fn=history)
    path = tmp_path / "fixture.json"
    path.write_text("{}")
    available, reasons = funding.statuses(pair, [path], [path])
    if mode == "crossing":
        assert all(available.values())
        window = funding.carry_window(pair, 0)
        assert window.days == tuple(days[1:])
        assert window.resolve().provenance["history_support"]["excluded_dates"] == 1
        with pytest.raises(W0Error, match=UNSUPPORTED_REASON):
            window.resolve(days[0])
    else:
        assert not any(available.values())
        assert reasons
        with pytest.raises(W0Error):
            funding.carry_window(pair, 0).resolve()


def test_carry_study_resets_basis_and_keeps_original_source_provenance(tmp_path):
    from moex_spread_lab.strategies.funding_carry.study import build_carry_study
    from strategy_fixtures import write_near_far_contracts

    contracts = write_near_far_contracts(
        tmp_path / "contracts.json", near={"secid": "CNYRUBF"}, far={"secid": "CRU3"}
    )

    def source(secid):
        return {
            "schema_version": "iss-history.v1",
            "secid": secid,
            "source": {"raw_response_sha256": [secid + "-original"]},
            "rows": [
                {"TRADEDATE": d, "SETTLEPRICE": value, "SWAPRATE": rate, "VOLUME": 0}
                for d, value, rate in [
                    ("2022-12-02", 999, None),
                    (FX_SUPPORTED_FROM, 10, 0.1),
                    ("2022-12-06", 11, 0.1),
                ]
            ],
        }

    study = build_carry_study(
        source("CNYRUBF"), source("CRU3"), contracts, near="CNYRUBF", far="CRU3", funding_regimes=()
    )
    assert [r["date"] for r in study["rows"]] == [FX_SUPPORTED_FROM, "2022-12-06"]
    assert study["rows"][0]["daily_basis_pnl_short_near_long_far"] == 0
    assert study["provenance"]["history_support"]["excluded_dates"] == 1
    assert study["provenance"]["near_history"]["source"]["raw_response_sha256"] == [
        "CNYRUBF-original"
    ]


def test_price_normalization_clips_before_benchmark_and_warmup(tmp_path):
    from moex_spread_lab.data.lake import BarSeries
    from moex_spread_lab.strategies.pair_screener.normalization import _normalized_series
    from strategy_fixtures import write_lqdt_lineage, write_near_far_contracts

    days = ["2022-12-02", FX_SUPPORTED_FROM, "2022-12-06"]
    contracts = write_near_far_contracts(
        tmp_path / "contracts.json", near={"secid": "CNYRUBF"}, far={"secid": "CRU3"}
    )
    # Deliberately no benchmark for the excluded date: it is not a required model input.
    benchmark = write_lqdt_lineage(tmp_path / "benchmark.json", dict.fromkeys(days[1:], 1.0))

    def bars(secid):
        return BarSeries(
            "iss-candles.v1",
            secid,
            24,
            "1d",
            tuple({"begin": d, "open": 10, "close": 10, "volume": 1} for d in days),
            secid,
            secid + "-sha",
            "legacy_json",
            (str(tmp_path), secid),
            {},
        )

    series = _normalized_series(
        bars("CNYRUBF"), bars("CRU3"), benchmark, contracts, near="CNYRUBF", far="CRU3"
    )
    assert [r["date"] for r in series["rows"]] == days[1:]
    assert series["provenance"]["history_support"]["requested_from"] == days[0]
    assert series["provenance"]["history_support"]["warmup"] == "effective_window_only"


def test_direct_price_engine_rejects_explicit_old_rows():
    from moex_spread_lab.strategies.pair_mean_reversion.engine import run_mean_reversion_baseline

    with pytest.raises(W0Error, match=UNSUPPORTED_REASON):
        run_mean_reversion_baseline({"near": "CNYRUBF", "rows": [{"date": "2022-12-02"}]})


def test_catalog_separates_raw_price_inventory_from_supported_calculation(tmp_path, monkeypatch):
    import importlib

    from moex_spread_lab.core.timeframes import get_timeframe

    catalog = importlib.import_module("moex_spread_lab.strategies.pair_screener.catalog")

    pair = {
        "pair_id": "CNYRUBF/CRZ2",
        "near": "CNYRUBF",
        "far": "CRZ2",
        "family": "perpetual_quarterly_same_asset",
    }
    days = ["2022-12-02", "2022-12-05", "2022-12-06"]
    monkeypatch.setitem(catalog.HISTORY_WINDOWS, pair["pair_id"], (days[0], days[-1]))
    monkeypatch.setattr(
        catalog,
        "_resolve_proof_availability",
        lambda *a: ({"mean_reversion": True, "funding_only": True}, {}),
    )
    monkeypatch.setattr(catalog, "_build_data_diagnostics", lambda *a: None)
    inputs = SimpleNamespace(
        root=tmp_path,
        benchmark=tmp_path / "benchmark",
        contracts=tmp_path / "contracts",
        candles=lambda *a: tmp_path / "candles",
        history_cache=lambda *a: tmp_path,
        summary=lambda *a, **kw: {"timestamps": set(days)},
    )
    entry = catalog._catalog_pair_entry(
        inputs, pair, get_timeframe("1d"), {}, {"CRZ2": {"expiry": days[-1]}}
    )
    assert entry["price_coverage"] == {"from": days[0], "to": days[-1], "observations": 3}
    assert entry["calculation_coverage"] == {"from": days[1], "to": days[-1], "observations": 2}
    assert entry["observations"] == 2
    assert entry["history_support"]["supported_from"] == days[1]
