"""Inspection and coverage never pretend unsupported prices are a financial proof."""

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
