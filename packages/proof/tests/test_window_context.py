"""Inspection and coverage never pretend unsupported prices are a financial proof."""

from types import SimpleNamespace

import pytest

from moex_spread_lab.core.settings import ResearchSettings, save_settings
from moex_spread_lab.core.w0 import W0Error
from moex_spread_lab.proof.service import ProofService
from moex_spread_lab.proof.window_context import window_context
from proof_fixtures import PAIR, fixture


def test_context_has_raw_prices_but_no_financial_result(tmp_path):
    fixture(tmp_path)
    service = ProofService(tmp_path)
    try:
        result = window_context(service, PAIR)
        assert result["financial_result"] is None
        assert len(result["legs"]) == 2
        assert all(leg["points"] for leg in result["legs"])
        assert not {"trades", "evaluation", "ledger", "summary"} & result.keys()
        meta = result["metadata"]
        assert (
            meta["price_coverage"]["observations"] >= meta["calculation_coverage"]["observations"]
        )
        with pytest.raises(W0Error):
            window_context(service, {**PAIR, "pair": "../../foreign"})
    finally:
        service.close()


@pytest.mark.parametrize("value", [0, -1, True, 1.5, "20", 10001])
def test_invalid_optuna_budget_rejected(tmp_path, value):
    with pytest.raises(W0Error):
        save_settings(tmp_path, {"optuna_trials": value})


def test_search_settings_are_copied_and_persisted(tmp_path):
    starts = {"mean_reversion": {"entry_z": 1.2, "exit_z": 0.2, "lookback": 7}}
    snapshot = ResearchSettings(optuna_trials=3, search_start_parameters=starts)
    starts["mean_reversion"]["lookback"] = 79
    assert snapshot.search_start_parameters["mean_reversion"]["lookback"] == 7
    saved = save_settings(
        tmp_path, {"optuna_trials": 3, "search_start_parameters": snapshot.search_start_parameters}
    )
    assert saved["optuna_trials"] == 3
    assert (
        ResearchSettings.load(tmp_path).search_start_parameters == snapshot.search_start_parameters
    )


def _stub_service(tmp_path, catalog_doc, closes=None, window=None):
    leg_closes = closes or {}

    def summary(_pair_id, secid, _timeframe):
        return {"closes": leg_closes[secid]}

    def calendar_window(_asset, _pair, _timeframe):
        return window

    return SimpleNamespace(
        root=tmp_path,
        catalog=lambda _settings: catalog_doc,
        screener_inputs=SimpleNamespace(summary=summary),
        calendar_data=SimpleNamespace(window=calendar_window),
    )


def test_calendar_context_plots_raw_quotes_not_lot_notionals(tmp_path):
    rows = [
        {
            "date": "2025-01-10",
            "near_close": 25_000.0,
            "far_close": 26_000.0,
            "near_price": 250.0,
            "far_price": 260.0,
        },
        {
            "date": "2025-01-13",
            "near_close": 25_100.0,
            "far_close": None,
            "near_price": 251.0,
            "far_price": None,
        },
    ]
    window = {"near": "SRH5", "far": "SRM5", "rows": rows}
    service = _stub_service(tmp_path, {}, window=window)
    result = window_context(
        service, {"universe": "calendar_native", "asset": "SR", "pair": "SRH5/SRM5"}
    )
    assert [leg["points"] for leg in result["legs"]] == [
        [{"time": "2025-01-10", "value": 250.0}, {"time": "2025-01-13", "value": 251.0}],
        [{"time": "2025-01-10", "value": 260.0}],
    ]
    assert "rows" not in result["metadata"]


def _pair_meta(**extra):
    return {"id": "CNYRUBF/CRZ4", "near": "CNYRUBF", "far": "CRZ4", **extra}


@pytest.mark.parametrize(
    ("meta", "last"),
    [
        (_pair_meta(price_coverage={"from": "2024-01-01", "to": "2024-12-18"}), "2024-12-18"),
        (_pair_meta(expiry="2024-12-19"), "2024-12-19"),
        # No known end: stop at the dated leg's last bar, not years of perpetual bars.
        (_pair_meta(), "2024-12-19"),
    ],
)
def test_expired_pair_context_never_plots_post_expiry_perpetual_bars(tmp_path, meta, last):
    perpetual = {f"{year}-12-{day}": 12.0 for year in (2024, 2025, 2026) for day in (17, 18, 19)}
    dated = {"2024-12-17": 12.1, "2024-12-18": 12.2, "2024-12-19": 12.3}
    service = _stub_service(
        tmp_path,
        {"pair_screen": {"pairs": [meta]}},
        closes={"CNYRUBF": perpetual, "CRZ4": dated},
    )
    result = window_context(service, {"universe": "pair_screen", "pair": "CNYRUBF/CRZ4"})
    for leg in result["legs"]:
        assert leg["points"][-1]["time"] == last
        assert leg["points"][0]["time"].startswith("2024-12-1")
