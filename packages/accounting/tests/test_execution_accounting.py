import importlib
import json
from collections.abc import Mapping
from dataclasses import FrozenInstanceError
from pathlib import Path
from types import MappingProxyType
from typing import Any

import pytest

from moex_spread_lab.accounting.account_risk import (
    AccountRiskError,
    ebs_undercovered_margin_charge,
)
from moex_spread_lab.accounting.costs import (
    TAKER_RATE_PERCENT,
    cost_totals,
    lqdt_overlay_values,
    side_cost,
    tariff_group,
    tariff_profile,
)
from moex_spread_lab.core.w0 import W0Error

NEAR = {
    "secid": "SBERF",
    "lot_size": 100,
    "tick_value": 1.0,
    "tick_size": 0.01,
    "initial_margin": 1000.0,
    "settlement": 100.0,
}
FAR = {
    "secid": "SRZ6",
    "lot_size": 100,
    "tick_value": 2.0,
    "tick_size": 1.0,
    "initial_margin": 1500.0,
    "settlement": 12500.0,
}


def test_costs_tariff_native_spread_and_totals() -> None:
    profile = tariff_profile(2.0)
    assert profile["broker_fee_schedule"][0] == {
        "from": None,
        "till": "2026-12-31",
        "rub_per_contract_per_side": 0.0,
    }
    cost = side_cost(profile, [(NEAR, 300.0)], 3, as_of="2026-11-02")
    assert cost == {"exchange_clearing": pytest.approx(27.0), "broker": 0.0, "slippage": 6.0}

    native = side_cost(
        profile, [(NEAR, 300.0), (FAR, 305.0)], 2, as_of="2026-11-02", native_spread=True
    )
    two_leg = side_cost(profile, [(NEAR, 300.0), (FAR, 305.0)], 2, as_of="2026-11-02")
    assert native["exchange_clearing"] == pytest.approx(two_leg["exchange_clearing"])
    assert (native["slippage"], two_leg["slippage"]) == (4.0, 12.0)

    custom = side_cost(
        profile,
        [({**NEAR, "secid": "X", "tariff_group": "currency"}, 10.0)],
        1,
        as_of="2026-11-02",
    )
    assert custom["exchange_clearing"] == pytest.approx(0.0462)
    assert cost_totals(
        [{"entry": {"costs": cost}, "exit": {"costs": cost}}, {"entry": {}, "exit": {}}]
    ) == {
        "exchange_clearing": 54.0,
        "broker": 0.0,
        "slippage": 12.0,
    }


def test_costs_honour_the_profile_rates_and_broker_fee() -> None:
    profile = {
        **tariff_profile(1.0, broker_fee=5.0, broker_fee_effective_to="2027-06-30"),
        "taker_rate_percent": {"currency": 99.0},
    }
    cost = side_cost(
        profile,
        [({"secid": "SiZ6", "tick_value": 1.0, "tick_size": 1.0}, 100000.0)],
        2,
        as_of="2026-11-02",
    )
    assert cost["exchange_clearing"] == pytest.approx(2 * 100000.0 * 99.0 / 100)
    assert cost["broker"] == pytest.approx(10.0)
    two_leg = side_cost(
        profile,
        [({"secid": "SiZ6", "tick_value": 1.0, "tick_size": 1.0}, 1.0)] * 2,
        3,
        as_of="2026-11-02",
    )
    assert two_leg["broker"] == pytest.approx(30.0)


def test_default_vtb_schedule_switches_to_one_rouble_on_2027_01_01() -> None:
    # VTB Appendix 9 (2026-07-31), item 3.2 (#472): 0 RUB through 2026-12-31, then RUB 1.
    profile = tariff_profile(1.0)
    legs = [(NEAR, 300.0), (FAR, 305.0)]
    assert side_cost(profile, legs, 3, as_of="2026-12-31")["broker"] == 0.0
    assert side_cost(profile, legs, 3, as_of="2027-01-01")["broker"] == pytest.approx(6.0)
    assert side_cost(profile, legs, 3, as_of="2031-05-20")["broker"] == pytest.approx(6.0)


def test_broker_fee_schedule_rejects_gaps_overlaps_and_bad_segments() -> None:
    base = tariff_profile(1.0)
    gap = [
        {"from": None, "till": "2026-12-31", "rub_per_contract_per_side": 0.0},
        {"from": "2027-02-01", "till": None, "rub_per_contract_per_side": 1.0},
    ]
    gapped = {**base, "broker_fee_schedule": gap}
    assert side_cost(gapped, [(NEAR, 1.0)], 1, as_of="2027-02-01")["broker"] == 1.0
    with pytest.raises(W0Error, match=r"…–2026-12-31, 2027-02-01–….*2027-01-15"):
        side_cost(gapped, [(NEAR, 1.0)], 1, as_of="2027-01-15")
    overlap = [gap[0], {**gap[1], "from": "2026-12-31"}]
    unordered = [gap[1], gap[0]]
    reversed_window = [{"from": "2027-02-01", "till": "2027-01-01", "rub_per_contract_per_side": 0}]
    for bad in (overlap, unordered, reversed_window, [], None, ["x"]):
        with pytest.raises(W0Error):
            side_cost({**base, "broker_fee_schedule": bad}, [(NEAR, 1.0)], 1, as_of="2026-11-02")


def test_costs_fail_closed_outside_the_broker_fee_window() -> None:
    profile = tariff_profile(1.0, broker_fee=0.0, broker_fee_effective_to="2026-12-31")
    assert side_cost(profile, [(NEAR, 300.0)], 1, as_of="2026-12-31")["broker"] == 0.0
    with pytest.raises(W0Error, match=r"только для периодов …–2026-12-31.*2027-01-01"):
        side_cost(profile, [(NEAR, 300.0)], 1, as_of="2027-01-01")
    with pytest.raises(W0Error, match="ISO trade date"):
        side_cost(profile, [(NEAR, 300.0)], 1, as_of="not-a-date")
    with pytest.raises(W0Error, match="taker_rate_percent"):
        side_cost({**profile, "taker_rate_percent": {}}, [(NEAR, 300.0)], 1, as_of="2026-11-02")
    with pytest.raises(W0Error, match="no taker rate"):
        side_cost(
            {**profile, "taker_rate_percent": {"stock": 1.0}},
            [({**NEAR, "tariff_group": "currency"}, 1.0)],
            1,
            as_of="2026-11-02",
        )
    for bad_fee, bad_window in (
        (-1.0, "2026-12-31"),
        (float("nan"), "2026-12-31"),
        (0.0, "31.12.2026"),
    ):
        with pytest.raises(W0Error):
            tariff_profile(1.0, broker_fee=bad_fee, broker_fee_effective_to=bad_window)


@pytest.mark.parametrize("bad", [-1, 10.5, True, "1"])
def test_costs_rejects_invalid_slippage_and_unknown_secid(bad: object) -> None:
    with pytest.raises(W0Error):
        tariff_profile(bad)
    with pytest.raises(W0Error):
        side_cost(tariff_profile(), [({**NEAR, "secid": "XX"}, 1.0)], 1, as_of="2026-11-02")


def test_lqdt_overlay_compounds_free_cash_and_flags_negative_only() -> None:
    flat = lqdt_overlay_values(1000.0, [0, 0, 0], [0, 0, 0], [1.0, 1.1, 1.21])
    held = lqdt_overlay_values(1000.0, [0, 0, 0], [0, 500, 500], [1.0, 1.1, 1.21])
    assert flat.values[-1] == pytest.approx(1210.0)
    assert held.values[-1] == pytest.approx(1160.0)
    assert (flat.shortfall_rows, flat.first_shortfall_index, flat.max_deficit) == (0, None, 0.0)
    covered = lqdt_overlay_values(100.0, [0, -20.0], [0, 80.0], [1.0, 1.0])
    assert covered.shortfall_rows == 0
    short = lqdt_overlay_values(100.0, [0, -150.0], [0, 80.0], [1.0, 1.0])
    assert short.shortfall_rows == 1
    assert (short.first_shortfall_index, short.max_deficit) == (1, 130.0)


def test_lqdt_overlay_does_not_finance_a_deficit_at_the_benchmark_rate() -> None:
    # free cash 100 earns +10% then loses 200 -> -90; the deficit then stays put
    # instead of compounding at +10% a step into -99 and -108.9.
    overlay = lqdt_overlay_values(100.0, [0, -200, -200, -200], [0, 0, 0, 0], [1, 1.1, 1.21, 1.331])
    assert overlay.values == pytest.approx([100.0, -90.0, -90.0, -90.0])
    assert overlay.shortfall_rows == 3
    assert overlay.first_shortfall_index == 1
    assert overlay.max_deficit == pytest.approx(90.0)
    recovered = lqdt_overlay_values(100.0, [0, -200, -150], [0, 0, 0], [1, 1.1, 1.21])
    assert recovered.values == pytest.approx([100.0, -90.0, -40.0])
    assert recovered.first_shortfall_index == 1
    assert recovered.max_deficit == pytest.approx(90.0)


@pytest.mark.parametrize(
    ("legs", "quantity", "message"),
    [
        ([(NEAR, 100.0)], 0, "quantity must be a positive integer"),
        ([(NEAR, 100.0)], -5, "quantity must be a positive integer"),
        ([(NEAR, 100.0)], 1.5, "quantity must be a positive integer"),
        ([(NEAR, 100.0)], True, "quantity must be a positive integer"),
        ([], 1, "at least one leg"),
        ([(NEAR, float("nan"))], 1, "price must be a finite positive"),
        ([(NEAR, 0.0)], 1, "price must be a finite positive"),
        ([({**NEAR, "tick_size": 0.0}, 1.0)], 1, "tick size must be a finite positive"),
        ([({**NEAR, "tick_value": -1.0}, 1.0)], 1, "tick value must be a finite positive"),
        (
            [({"secid": "X", "tariff_group": "bogus", "tick_value": 1.0, "tick_size": 1.0}, 1.0)],
            1,
            "no taker rate for bogus",
        ),
        ([({"tick_value": 1.0, "tick_size": 1.0}, 1.0)], 1, "missing its secid"),
        ([(NEAR, 100.0)], 1, "slippage ticks must be a finite non-negative"),
    ],
)
def test_side_cost_rejects_invalid_legs_and_quantities(
    legs: list[tuple[dict[str, Any], float]], quantity: object, message: str
) -> None:
    profile = tariff_profile()
    if "slippage" in message:
        profile = {**profile, "slippage_ticks": float("nan")}
    with pytest.raises(W0Error, match=message):
        side_cost(profile, legs, quantity, as_of="2026-11-02")  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("secid", "group"),
    [
        ("SiH7", "currency"),
        ("EuH7", "currency"),
        ("MMH7", "index"),
        ("MXZ6", "index"),
        ("MXH7", "index"),
        ("S2H7", "commodity"),
        ("GDZ6", "commodity"),
        ("GNZ6", "commodity"),
        ("GNH7", "commodity"),
        ("SRH7", "stock"),
        ("RBH7", "interest"),
        ("SiZ6", "currency"),
        ("SBERF", "perpetual_stock"),
        ("GAZPF", "perpetual_stock"),
        ("BTCUSDF", "digital"),
        ("IMOEXF", "index"),
        ("CNYRUBF", "currency"),
        ("BRX6", "commodity"),
        ("LKH7", "stock"),
        ("RIZ6", "index"),
        ("EDH7", "currency"),
        ("UCH7", "currency"),
        ("PTH7", "commodity"),
        ("NGF7", "commodity"),
        # Malformed codes carrying two expiry-like suffixes must fail closed:
        # a second strip would misclassify MXH7Z6 as index and GDH7Z6 as commodity.
        ("MXH7Z6", None),
        ("GDH7Z6", None),
        ("MMH7Z6", None),
        ("SiH7Z6", None),
        ("S2H7Z6", None),
    ],
)
def test_tariff_group_covers_current_and_next_quarter_series(secid: str, group: str | None) -> None:
    assert tariff_group(secid) == group


def test_tariff_profile_is_compiled_immutable_and_keeps_legacy_mapping_view() -> None:
    profile = tariff_profile(2.0)
    assert isinstance(profile, Mapping)
    assert isinstance(profile.taker_rates, MappingProxyType)
    assert profile["broker_fee_schedule"][0] == {
        "from": None,
        "till": "2026-12-31",
        "rub_per_contract_per_side": 0.0,
    }
    with pytest.raises(FrozenInstanceError):
        profile.__setattr__("slippage_ticks", 0.0)
    profile["taker_rate_percent"]["index"] = 0.0
    assert profile.taker_rates["index"] == TAKER_RATE_PERCENT["index"]
    assert dict(profile)["taker_rate_percent"] == dict(profile.taker_rates)


def test_side_cost_compiled_and_legacy_profiles_are_conformant() -> None:
    profile = tariff_profile(2.0, broker_fee=5.0, broker_fee_effective_to="2027-06-30")
    legacy = dict(profile)
    legs = [(NEAR, 300.0), (FAR, 305.0)]
    for native_spread in (False, True):
        assert side_cost(profile, legs, 3, as_of="2026-11-02", native_spread=native_spread) == (
            side_cost(legacy, legs, 3, as_of="2026-11-02", native_spread=native_spread)
        )


def test_side_cost_compiled_and_legacy_profiles_keep_identical_errors() -> None:
    profile = tariff_profile(1.0, broker_fee=0.0, broker_fee_effective_to="2026-12-31")
    messages = []
    for candidate in (profile, dict(profile)):
        with pytest.raises(W0Error) as error:
            side_cost(candidate, [(NEAR, 300.0)], 1, as_of="2027-01-01")
        messages.append(str(error.value))
    assert messages[0] == messages[1]


def test_tariff_profile_returns_an_independent_rate_table() -> None:
    first, second = tariff_profile(), tariff_profile()
    first["taker_rate_percent"]["index"] = 0.0
    assert second["taker_rate_percent"]["index"] == TAKER_RATE_PERCENT["index"]
    assert tariff_profile()["taker_rate_percent"]["index"] == TAKER_RATE_PERCENT["index"]


def test_side_cost_prices_a_next_quarter_series_without_a_code_change() -> None:
    profile = tariff_profile()
    for secid in ("SiH7", "EuH7", "MMH7", "S2H7"):
        cost = side_cost(
            profile,
            [({"secid": secid, "tick_value": 1.0, "tick_size": 1.0}, 100.0)],
            1,
            as_of="2026-11-02",
        )
        assert cost["exchange_clearing"] > 0


def test_cost_totals_keeps_every_component_or_fails_closed() -> None:
    trade = {
        "entry": {"costs": {"exchange_clearing": 1.0, "broker": 0.5, "slippage": 2.0}},
        "exit": {"costs": {"exchange_clearing": 3.0, "broker": 0.5, "slippage": 4.0}},
    }
    totals = cost_totals([trade, {"entry": {}, "exit": {}}])
    assert totals == {"exchange_clearing": 4.0, "broker": 1.0, "slippage": 6.0}
    assert sum(totals.values()) == pytest.approx(11.0)
    with pytest.raises(W0Error, match="unknown cost component clearing_fee"):
        cost_totals([{"entry": {"costs": {"clearing_fee": 7.0}}, "exit": {}}])
    for bad in (None, float("nan"), float("inf"), True, "1"):
        with pytest.raises(W0Error, match="must be a finite RUB amount"):
            cost_totals([{"entry": {"costs": {"slippage": bad}}, "exit": {}}])
    with pytest.raises(W0Error, match="must be a cost block"):
        cost_totals([{"entry": {"costs": {}}, "exit": []}])


@pytest.mark.parametrize(
    ("capital", "pnl", "margins", "prices", "message"),
    [
        (100.0, [0, 1, 2], [0, 0], [1, 1, 1], "align row by row"),
        (100.0, [0], [0, 0, 0], [1, 1, 1], "align row by row"),
        (100.0, [0, 1, 2], [0, 0, 0], [1, 0, 1], "benchmark prices must be >"),
        (100.0, [0, float("nan")], [0, 0], [1, 1], "cumulative pnl must be finite"),
        (100.0, [0, float("inf")], [0, 0], [1, 1], "cumulative pnl must be finite"),
        (100.0, [0, 1], [0, -1], [1, 1], "margins must be >= 0.0"),
        (0.0, [0], [0], [1], "capital must be a finite positive"),
        (-5.0, [0], [0], [1], "capital must be a finite positive"),
        (float("nan"), [0], [0], [1], "capital must be a finite positive"),
        (100.0, [], [], [], "cannot be empty"),
    ],
)
def test_lqdt_overlay_validates_its_inputs(
    capital: float,
    pnl: list[float],
    margins: list[float],
    prices: list[float],
    message: str,
) -> None:
    with pytest.raises(W0Error, match=message):
        lqdt_overlay_values(capital, pnl, margins, prices)


def test_lqdt_overlay_accepts_a_negative_cumulative_pnl() -> None:
    overlay = lqdt_overlay_values(100.0, [0, -5, -10], [0, 0, 0], [1, 1.1, 1.21])
    assert overlay.values == pytest.approx([100.0, 105.0, 110.5])
    assert overlay.shortfall_rows == 0


def test_ebs_charge_and_validation() -> None:
    assert ebs_undercovered_margin_charge(12000.0, 10000.0, key_rate=0.14, days=5) == pytest.approx(
        2000.0 * 0.16 * 5 / 365.0
    )
    assert ebs_undercovered_margin_charge(5000.0, 10000.0) == 0.0
    for gross, cash, rate, days in (
        (-1.0, 0.0, 0.14, 1),
        (1.0, -1.0, 0.14, 1),
        (1.0, 0.0, -0.1, 1),
        (1.0, 0.0, 0.14, -1),
    ):
        with pytest.raises(AccountRiskError):
            ebs_undercovered_margin_charge(gross, cash, key_rate=rate, days=days)


@pytest.mark.parametrize(
    "name",
    [
        "accounting.ledger",
        "accounting.portfolio",
        "accounting.research",
        "accounting.research_intake",
        "accounting.research_simulation",
        "accounting.validation",
        "account_risk",
        "costs",
        "ledger",
        "portfolio",
        "position_sizing",
        "research",
        "validation",
    ],
)
def test_retired_modules_are_removed(name: str) -> None:
    module = f"moex_spread_lab.{name}"
    with pytest.raises(ModuleNotFoundError) as exc:
        importlib.import_module(module)
    assert exc.value.name == module


def test_costs_exposes_only_canonical_helpers() -> None:
    from moex_spread_lab import accounting
    from moex_spread_lab.accounting import costs

    assert accounting.lqdt_overlay_values is lqdt_overlay_values
    assert not hasattr(costs, "_cost_totals")


def test_accounting_manifest_exposes_only_live_contracts() -> None:
    manifest = json.loads((Path(__file__).parents[1] / "manifest.json").read_text(encoding="utf-8"))
    assert set(manifest["capabilities"]) == {
        "moex_tariff_costs",
        "matched_lqdt_wealth_overlay",
        "causal_position_sizing",
    }
    assert manifest["inputs"] == ["iss-intake.v1"]
    assert manifest["outputs"] == ["cost-profile.v3"]
    assert manifest["contract_version"] == "msl-accounting.v2"


def test_retired_risk_screen_has_no_api_or_cli_entry_point() -> None:
    from importlib.metadata import entry_points

    from moex_spread_lab import accounting
    from moex_spread_lab.accounting import account_risk

    for name in ("assess_vtb_pair", "DEFAULT_STRESS_VM_BUFFER", "DEFAULT_UNCERTAINTY_BUFFER"):
        assert not hasattr(accounting, name)
        assert not hasattr(account_risk, name)
    assert all(p.name != "accounting" for p in entry_points(group="moex_spread_lab.cli"))
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("moex_spread_lab.accounting.cli")
