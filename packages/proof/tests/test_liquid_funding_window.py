"""Perpetual-leg funding on a liquid window `[L, R]` (issue #602).

Positions open at L, so a SWAPRATE gap in the warmup before L must not block the
window. Gaps inside `[L, R]` that cannot be averaged still fail closed, and the
full-history path is unchanged.
"""

from __future__ import annotations

import pytest

from moex_spread_lab.core.w0 import W0Error
from moex_spread_lab.proof.pair_funding_replay import replay_daily_pair_funding
from moex_spread_lab.strategies.funding_carry.proof_funding import (
    FundingTimeline,
    FundingWindow,
)

FULL = [f"2026-01-{day:02d}" for day in range(1, 9)]
L_DAY, R_DAY = FULL[3], FULL[7]
TRADES = [
    {
        "side": "long_spread",
        "entry": {"date": FULL[4]},
        "exit": {"date": FULL[6]},
        "open_at_end": False,
    }
]


def _run(gaps: tuple[str, ...], bounds: tuple[str | None, str | None]):
    rates: dict[str, float | None] = dict.fromkeys(FULL, 0.1)
    for day in gaps:
        rates[day] = None
    window = FundingWindow(FundingTimeline("TEST", rates, FULL), FULL, validation_percent=0)
    return replay_daily_pair_funding(
        FULL, TRADES, window, near_lot_size=1, quantity=1, bounds=bounds
    )


def _funding_from(result, day: str) -> list[tuple[str, object]]:
    return [(row["date"], row["funding_rub"]) for row in result["daily"] if row["date"] >= day]


def test_gap_before_L_does_not_block_the_liquid_window() -> None:
    control = _run((), (L_DAY, R_DAY))
    gapped = _run((FULL[0],), (L_DAY, R_DAY))

    assert _funding_from(gapped, L_DAY) == _funding_from(control, L_DAY)


def test_unfillable_gap_inside_the_window_still_fails_closed() -> None:
    # The last session has no right-hand anchor, so no average can cover it.
    with pytest.raises(W0Error, match="SWAPRATE"):
        _run((R_DAY,), (L_DAY, R_DAY))


def test_gap_before_L_still_blocks_the_full_history() -> None:
    with pytest.raises(W0Error, match="SWAPRATE"):
        _run((FULL[0],), (None, None))


def _unit_schedule(gaps: tuple[str, ...], bounds: tuple[str | None, str | None]):
    from moex_spread_lab.proof.pair_funding_replay import _daily_unit_funding

    rates: dict[str, float | None] = dict.fromkeys(FULL, 0.1)
    for day in gaps:
        rates[day] = None
    window = FundingWindow(FundingTimeline("TEST", rates, FULL), FULL, validation_percent=0)
    return _daily_unit_funding(FULL, window, through=None, near_lot_size=1, bounds=bounds)


def test_unit_schedule_before_L_needs_no_rate_and_matches_control_from_L() -> None:
    # The plugin route uses the unit schedule, not the trade replay, so cover it too.
    control = _unit_schedule((), (L_DAY, R_DAY))
    gapped = _unit_schedule((FULL[0],), (L_DAY, R_DAY))

    assert _funding_from(gapped, L_DAY) == _funding_from(control, L_DAY)
    before = [row for row in gapped["daily"] if row["date"] < L_DAY]
    assert before and all(row["funding_rub"] == 0.0 for row in before)


def test_unit_schedule_full_history_gap_before_L_still_fails_closed() -> None:
    with pytest.raises(W0Error, match="SWAPRATE"):
        _unit_schedule((FULL[0],), (None, None))
