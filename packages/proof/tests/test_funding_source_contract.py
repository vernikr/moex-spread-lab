"""Guard source units and session distinctions documented by the #412 audit."""

import pytest

from moex_spread_lab.core.w0 import W0Error
from moex_spread_lab.proof.pair_funding_replay import replay_pair_funding
from moex_spread_lab.strategies.funding_carry.timeline import FundingTimeline, published_rates


@pytest.mark.parametrize(
    "secid,lot",
    [
        ("CNYRUBF", 1000),
        ("USDRUBF", 1000),
        ("EURRUBF", 1000),
        ("SBERF", 100),
        ("GAZPF", 100),
        ("IMOEXF", 10),
        ("RGBIF", 100),
        ("GLDRUBF", 1),
        ("SLVRUBF", 100),
        ("BTCUSDF", 1),
    ],
)
@pytest.mark.parametrize("side,sign", [("long_spread", -1), ("short_spread", 1)])
def test_published_rub_rate_scales_only_by_position_lot_and_quantity(secid, lot, side, sign):
    # Contract lots are test examples, not a second production terms registry.
    days = ["2026-10-12", "2026-10-13", "2026-10-14", "2026-10-15"]
    rates = published_rates(
        secid,
        [
            {"SECID": secid, "TRADEDATE": d, "SWAPRATE": rate, "SWAPRATE_CURR": 999, "VOLUME": 0}
            for d, rate in zip(days, [0.2, -0.3, 0, 10], strict=True)
        ],
    )
    trade = {
        "open_at_end": False,
        "side": side,
        "entry": {"date": days[0]},
        "exit": {"date": days[-1]},
    }
    rows = replay_pair_funding(days, [trade], rates, near_lot_size=lot, quantity=3)
    assert [r["funding_rub"] for r in rows] == pytest.approx(
        [sign * 0.2 * lot * 3, sign * -0.3 * lot * 3, 0, 0]
    )
    assert rows[2]["funding_status"] == "applied"  # Published zero, held position.
    assert rows[-1]["funding_status"] == "not_held"  # Executable exit precedes event.


def test_working_saturday_is_not_classified_as_additional_weekend_session():
    # 2025-11-01 is a Saturday with published SWAPRATE in the audited inputs.
    day = "2025-11-01"
    book = FundingTimeline("IMOEXF", {day: 1.25}, [day])
    mark = book.require([day])[day]
    assert (mark.kind, mark.value) == ("published", 1.25)
    trade = {
        "open_at_end": False,
        "side": "long_spread",
        "entry": {"date": day},
        "exit": {"date": "2025-11-03"},
    }
    rows = replay_pair_funding(
        [day, "2025-11-03"], [trade], {day: mark.value}, near_lot_size=10, quantity=2
    )
    assert rows[0]["funding_rub"] == -25


def test_unclassified_weekend_candle_does_not_prove_an_independent_clearing():
    days = ["2025-08-22", "2025-08-23", "2025-08-25"]
    # The launch-day exception cannot be blindly extended, nor may an interior
    # candle authorize a retrospective estimate without clearing evidence.
    book = FundingTimeline("IMOEXF", {days[0]: 1, days[-1]: 2}, days)
    with pytest.raises(W0Error, match="не подтверждён отдельный клиринг"):
        book.require(days)


def test_nonclearing_does_not_invent_a_contract_or_a_cash_payment():
    days = ["2025-08-15", "2025-08-16", "2025-08-17", "2025-08-18"]
    book = FundingTimeline("IMOEXF", {days[0]: 1, days[-1]: 2}, days)
    marks = book.require(days)
    rates = {d: m.value for d, m in marks.items() if m.value is not None}
    trade = {
        "side": "short_spread",
        "entry": {"date": days[0]},
        "exit": {"date": days[-1]},
        "open_at_end": True,
    }
    rows = replay_pair_funding(
        days,
        [trade],
        rates,
        near_lot_size=10,
        quantity=2,
        no_clearing_dates=days[1:3],
    )
    assert [r["funding_rub"] for r in rows] == [20, 0, 0, 40]
    assert [r["funding_status"] for r in rows] == [
        "applied",
        "no_clearing",
        "no_clearing",
        "applied",
    ]
    assert all(r["position_at_clearing"] == -1 for r in rows)
