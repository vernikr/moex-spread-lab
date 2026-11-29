"""The exact lot wins; only tick size may come from a compatible current donor."""

import pytest

from moex_spread_lab.core.margin import contracts_margin
from moex_spread_lab.core.w0 import validate_contract_terms
from moex_spread_lab.data.iss.contract_description import contract_record, description
from moex_spread_lab.data.iss.iss_http import IssIntakeError

FIELDS = {
    "SECID": "CRH5",
    "LOTSIZE": "1000",
    "UNIT": "в российских рублях за 1 юань",
    "ASSETCODE": "CNY",
    "LSTDELDATE": "2025-03-20",
}
DONOR = {
    "secid": "CRZ9",
    "asset_code": "CNY",
    "lot_size": 1000,
    "tick_size": 0.001,
    "tick_value": 999,
    "expiry": "2099-12-20",
    "initial_margin": 99999,
    "source": {"received_at": "test"},
}


def test_primary_description_and_explicit_tick_fallback():
    block = {"description": {"columns": ["name", "value"], "data": list(FIELDS.items())}}
    fields = description(block, "CRH5")
    record = contract_record(fields, None, DONOR, {"url": "exact", "received_at": "test"})
    assert record["tick_value"] == 1
    assert record["initial_margin"] is None
    assert record["historical_evidence"] is False
    terms = validate_contract_terms("CRH5", record)
    assert terms["tick_size_source"]["secid"] == "CRZ9"
    assert contracts_margin(terms, terms, 10, 12, 2) == 2400


def test_exact_tick_has_priority():
    record = contract_record(FIELDS, {**DONOR, "secid": "CRH5", "tick_size": 0.01}, DONOR, {})
    assert record["tick_size"] == 0.01
    assert record["tick_value"] == 10
    assert record["historical_evidence"] is False


@pytest.mark.parametrize(
    "patch", [{"asset_code": "USD"}, {"lot_size": 100}, {"expiry": "2020-01-01"}, {"tick_size": -1}]
)
def test_incompatible_donors_fail_closed(patch):
    with pytest.raises(IssIntakeError):
        contract_record(FIELDS, None, {**DONOR, **patch}, {})


@pytest.mark.parametrize(
    "patch", [{"UNIT": "в долларах США"}, {"LOTSIZE": "0"}, {"LOTSIZE": "nan"}]
)
def test_missing_rub_economics_never_uses_donor_tick_value(patch):
    with pytest.raises(IssIntakeError):
        contract_record({**FIELDS, **patch}, None, DONOR, {})
