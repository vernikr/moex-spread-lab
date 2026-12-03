"""The single sizing policy: max_affordable, with fixed contract counts refused up front."""

from __future__ import annotations

import pytest

from moex_spread_lab.accounting.position_sizing import AUTO_SIZING
from moex_spread_lab.core.w0 import W0Error
from moex_spread_lab.proof.pair_route import check_sizing_request
from moex_spread_lab.proof.request_validation import validate

FIXED_REFUSED = "Фиксированное количество"


@pytest.mark.parametrize("selection", [{}, {"sizing": None}, {"sizing": AUTO_SIZING}])
def test_automatically_sized_requests_are_accepted(selection):
    check_sizing_request(selection)
    validate({**selection, "strategy": "mean_reversion", "parameters": {}})


@pytest.mark.parametrize("selection", [{"quantity": 1}, {"quantity": 4}, {"sizing": "fixed_4"}])
def test_fixed_size_requests_fail_closed_on_the_route(selection):
    with pytest.raises(W0Error):
        check_sizing_request(selection)


@pytest.mark.parametrize("selection", [{"quantity": 1}, {"quantity": 4}])
def test_fixed_size_requests_fail_closed_on_the_api(selection):
    with pytest.raises(W0Error, match=FIXED_REFUSED):
        validate({**selection, "strategy": "mean_reversion", "parameters": {}})


@pytest.mark.parametrize("policy", ["fixed_4", "kelly"])
def test_unknown_sizing_policy_is_refused_by_name(policy):
    with pytest.raises(W0Error, match="режим расчёта размера"):
        check_sizing_request({"sizing": policy})
    with pytest.raises(W0Error, match="режим расчёта размера"):
        validate({"sizing": policy, "strategy": "mean_reversion", "parameters": {}})
