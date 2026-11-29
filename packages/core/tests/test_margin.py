"""Conformance for the explicit temporary pair-margin assumption."""

import math

import pytest

from moex_spread_lab.core.margin import (
    MARGIN_METHOD,
    contracts_margin,
    leg_notional,
    margin_metadata,
    pair_margin,
)
from moex_spread_lab.core.settings import ResearchSettings, read_settings, save_settings
from moex_spread_lab.core.w0 import W0Error, validate_contract_terms


@pytest.mark.parametrize(
    ("near", "far", "expected"),
    [(100000, 100000, 10000), (100000, -120000, 12000), (-200000, 240000, 24000), (0, 0, 0)],
)
def test_margin_uses_larger_absolute_quantity_inclusive_notional(near, far, expected):
    assert pair_margin(near, far) == expected


def test_contract_multipliers_quantities_and_rub_point_conversion():
    full = {"tick_size": 0.1, "tick_value": 10}
    mini = {"tick_size": 0.1, "tick_value": 1}
    assert pair_margin(leg_notional(full, 100, 1), leg_notional(mini, 100, -10)) == 1000
    assert contracts_margin(full, mini, 100, 100, 2) == 2000
    assert contracts_margin({**mini, "tick_value": 8.5}, mini, 100, 100) == 850


@pytest.mark.parametrize("bad", [None, True, math.nan, math.inf, "100"])
def test_missing_and_nonfinite_inputs_never_become_zero(bad):
    with pytest.raises(W0Error):
        pair_margin(bad, 1)
    with pytest.raises(W0Error):
        leg_notional({"tick_size": 1, "tick_value": bad}, 10)


def test_settings_roundtrip_and_fixed_rate_metadata(tmp_path):
    assert read_settings(tmp_path)["margin_method"] == MARGIN_METHOD
    saved = save_settings(tmp_path, {"margin_method": MARGIN_METHOD})
    assert ResearchSettings.load(tmp_path).margin_method == saved["margin_method"]
    assert ResearchSettings().metadata().items() >= margin_metadata().items()
    for patch in ({"margin_method": "exchange"}, {"margin_rate": 0.2}):
        with pytest.raises(W0Error):
            save_settings(tmp_path, patch)


def test_standalone_go_not_required_but_contract_economics_still_required():
    contract = {"lot_size": 1000, "tick_size": 0.001, "tick_value": 1, "source_vintage": "test"}
    assert validate_contract_terms("CRH3", contract)["initial_margin"] is None
    for key in ("lot_size", "tick_size", "tick_value", "source_vintage"):
        with pytest.raises(W0Error):
            validate_contract_terms("CRH3", {k: v for k, v in contract.items() if k != key})


def test_window_margin_requires_explicit_marks_and_ignores_snapshot_prices():
    from moex_spread_lab.core.margin import maximum_contracts_margin

    terms = {"tick_size": 1, "tick_value": 1000, "settlement": None}
    marks = [(10.0, 12.0), (15.0, 11.0), (9.0, 13.0)]
    assert maximum_contracts_margin(terms, terms, marks) == 1500
    assert maximum_contracts_margin({**terms, "settlement": 999999}, terms, marks) == 1500
    with pytest.raises(W0Error, match="synchronized"):
        maximum_contracts_margin(terms, terms, [])
    with pytest.raises(W0Error):
        maximum_contracts_margin(terms, terms, [(10.0, float("nan"))])
