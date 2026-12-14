"""Liquid sub-period contract (issue #602): scores, Kadane truncation and session mapping."""

from __future__ import annotations

import math
import random

import pytest

from moex_spread_lab.core.liquidity import (
    LiquidityUnavailableError,
    liquid_sub_period,
    liquidity_bars,
    liquidity_score,
    liquidity_threshold,
    max_sum_segment,
    pair_volume,
    reference_position,
    session_indices,
)

UNIT_CONTRACT = {"tick_value": 1.0, "tick_size": 1.0}


def _brute_best(scores: list[float]) -> float | None:
    best = None
    for first in range(len(scores)):
        total = 0.0
        for last in range(first, len(scores)):
            total += scores[last]
            if best is None or total > best:
                best = total
    return best if best is not None and best > 0 else None


def test_threshold_is_derived_from_entry_volume_cap() -> None:
    assert liquidity_threshold(5.0) == 20.0
    assert liquidity_threshold(100.0) == 1.0
    for bad in (0.0, -1.0, math.nan, math.inf):
        with pytest.raises(LiquidityUnavailableError):
            liquidity_threshold(bad)


def test_reference_position_floors_capital_over_margin_and_fails_closed() -> None:
    assert reference_position(30_000.0, 10.0) == 3000
    assert reference_position(30_000.0, 7.0) == 4285  # floor, not round
    assert reference_position(30_000.0, 40_000.0) == 0  # Q_t = 0 -> bar fails
    assert reference_position(30_000.0, 0.0) == 0
    assert reference_position(30_000.0, math.nan) == 0


def test_pair_volume_is_leg_minimum_and_voids_bad_values() -> None:
    assert pair_volume(120, 80) == 80.0
    assert pair_volume(None, 80) == 0.0
    assert pair_volume(True, 80) == 0.0
    assert pair_volume(-5, 80) == 0.0
    assert pair_volume(math.inf, 80) == 0.0


def test_discrete_score_is_exact_at_threshold() -> None:
    # r_min = 20 with cap 5.0: V / Q == 20 exactly at V = 60, Q = 3.
    assert liquidity_score(60.0, 3, entry_volume_cap_percent=5.0, variant="kadane_discrete") == 0
    assert liquidity_score(61.0, 3, entry_volume_cap_percent=5.0, variant="kadane_discrete") == 1
    assert liquidity_score(59.0, 3, entry_volume_cap_percent=5.0, variant="kadane_discrete") == -1
    assert liquidity_score(0.0, 3, entry_volume_cap_percent=5.0, variant="kadane_discrete") == -1


def test_log_score_floors_zero_volume_at_one_contract() -> None:
    position = 3000
    expected = math.log(1 / (position * 20.0))
    got = liquidity_score(0.0, position, entry_volume_cap_percent=5.0, variant="kadane_log")
    assert got == pytest.approx(expected, rel=0, abs=1e-12)
    assert math.isfinite(got)
    exact = liquidity_score(
        20.0 * position, position, entry_volume_cap_percent=5.0, variant="kadane_log"
    )
    assert exact == pytest.approx(0.0, abs=1e-12)  # r_t == r_min


def test_zero_reference_position_scores_as_fail_in_both_variants() -> None:
    assert liquidity_score(1e9, 0, entry_volume_cap_percent=5.0, variant="kadane_discrete") == -1.0
    assert liquidity_score(1e9, 0, entry_volume_cap_percent=5.0, variant="kadane_log") == -1.0


def test_unknown_variant_is_rejected() -> None:
    with pytest.raises(LiquidityUnavailableError):
        liquidity_score(1.0, 1, entry_volume_cap_percent=5.0, variant="full")


def test_kadane_picks_the_positive_run_and_reports_its_sum() -> None:
    assert max_sum_segment([-3, 2, 2, -1, 4, -9]) == (1, 4, 7.0)
    assert max_sum_segment([5]) == (0, 0, 5.0)


def test_kadane_returns_none_when_no_positive_segment_exists() -> None:
    assert max_sum_segment([]) is None
    assert max_sum_segment([-1, -2]) is None
    assert max_sum_segment([0, 0, -1]) is None  # zero sum is not liquid evidence
    assert max_sum_segment([-1.0, -1.0]) is None


def test_fail_bar_is_a_penalty_not_a_cut_in_the_log_variant() -> None:
    # A bar with Q_t = 0 scores -1 and sits inside the segment: 3 - 1 + 2 = 4 beats 3.
    assert max_sum_segment([3.0, -1.0, 2.0]) == (0, 2, 4.0)


def test_kadane_ties_keep_earliest_end_and_shortest_start() -> None:
    # Two disjoint maxima of sum 2: the earlier one wins.
    assert max_sum_segment([1, 1, -5, 1, 1]) == (0, 1, 2.0)
    # Zero-score bars never extend a segment on a tie.
    assert max_sum_segment([0, 1, 0]) == (1, 1, 1.0)


@pytest.mark.parametrize("seed", range(20))
def test_kadane_matches_bruteforce_on_discrete_scores(seed: int) -> None:
    rng = random.Random(seed)
    scores = [float(rng.choice((-1, 0, 1))) for _ in range(rng.randint(1, 40))]
    segment = max_sum_segment(scores)
    expected = _brute_best(scores)
    if expected is None:
        assert segment is None
    else:
        assert segment is not None
        first, last, total = segment
        assert total == expected == sum(scores[first : last + 1])


@pytest.mark.parametrize("seed", range(20))
def test_kadane_matches_bruteforce_on_log_scores(seed: int) -> None:
    rng = random.Random(1000 + seed)
    scores = [rng.uniform(-2.0, 2.0) for _ in range(rng.randint(1, 60))]
    segment = max_sum_segment(scores)
    expected = _brute_best(scores)
    if expected is None:
        assert segment is None
    else:
        assert segment is not None
        first, last, total = segment
        assert total == pytest.approx(expected, rel=1e-9, abs=1e-9)
        assert sum(scores[first : last + 1]) == pytest.approx(total, rel=1e-9, abs=1e-9)


def _row(session: str, near_close: float, far_close: float, near_vol: int, far_vol: int) -> dict:
    return {
        "session_date": session,
        "near_close": near_close,
        "far_close": far_close,
        "near_volume": near_vol,
        "far_volume": far_vol,
    }


def test_end_to_end_liquid_period_on_daily_rows() -> None:
    rows = [
        _row("2026-01-01", 100.0, 100.0, 10, 10),  # r = 10 / 3000 -> fail
        _row("2026-01-02", 100.0, 100.0, 90_000, 90_000),  # clearly liquid
        _row("2026-01-03", 100.0, 100.0, 120_000, 90_000),  # liquid, leg min binds
        _row("2026-01-04", 100.0, 100.0, 1, 1),
    ]
    bars = liquidity_bars(
        rows,
        near_contract=UNIT_CONTRACT,
        far_contract=UNIT_CONTRACT,
        initial_capital_rub=30_000.0,
        entry_volume_cap_percent=5.0,
        variant="kadane_discrete",
    )
    assert [bar.score for bar in bars] == [-1.0, 1.0, 1.0, -1.0]
    period = liquid_sub_period(bars, variant="kadane_discrete")
    assert (period.first_session, period.last_session) == ("2026-01-02", "2026-01-03")
    assert (period.first_index, period.last_index) == (1, 2)


def test_zero_margin_bars_do_not_crash_and_fail() -> None:
    bars = liquidity_bars(
        [_row("2026-01-01", 0.0, 0.0, 10**6, 10**6)],
        near_contract=UNIT_CONTRACT,
        far_contract=UNIT_CONTRACT,
        initial_capital_rub=30_000.0,
        entry_volume_cap_percent=5.0,
        variant="kadane_log",
    )
    assert bars[0].reference_position == 0
    assert bars[0].ratio is None
    assert bars[0].score == -1.0  # finite penalty, never a hard cut of the Kadane segment


def test_all_negative_history_is_unavailable_not_full_fallback() -> None:
    bars = liquidity_bars(
        [_row("2026-01-01", 100.0, 100.0, 1, 1), _row("2026-01-02", 100.0, 100.0, 2, 2)],
        near_contract=UNIT_CONTRACT,
        far_contract=UNIT_CONTRACT,
        initial_capital_rub=30_000.0,
        entry_volume_cap_percent=5.0,
        variant="kadane_discrete",
    )
    with pytest.raises(LiquidityUnavailableError, match="not positive"):
        liquid_sub_period(bars, variant="kadane_discrete")
    with pytest.raises(LiquidityUnavailableError):
        liquid_sub_period([], variant="kadane_log")


def test_session_mapping_is_inclusive_on_both_ends_for_intraday_bars() -> None:
    # Hourly search bars carry repeated session dates; both ends must keep whole sessions.
    sessions = ["2026-01-01"] * 3 + ["2026-01-02"] * 2 + ["2026-01-03"] * 4
    period = liquid_sub_period(
        liquidity_bars(
            [
                _row("2026-01-01", 100.0, 100.0, 1, 1),
                _row("2026-01-02", 100.0, 100.0, 90_000, 90_000),
                _row("2026-01-03", 100.0, 100.0, 1, 1),
            ],
            near_contract=UNIT_CONTRACT,
            far_contract=UNIT_CONTRACT,
            initial_capital_rub=30_000.0,
            entry_volume_cap_percent=5.0,
            variant="kadane_discrete",
        ),
        variant="kadane_discrete",
    )
    assert session_indices(sessions, period) == (3, 4)


def test_session_mapping_fails_when_no_bar_falls_inside() -> None:
    period = liquid_sub_period(
        liquidity_bars(
            [_row("2026-01-02", 100.0, 100.0, 90_000, 90_000)],
            near_contract=UNIT_CONTRACT,
            far_contract=UNIT_CONTRACT,
            initial_capital_rub=30_000.0,
            entry_volume_cap_percent=5.0,
            variant="kadane_discrete",
        ),
        variant="kadane_discrete",
    )
    with pytest.raises(LiquidityUnavailableError, match="no bars"):
        session_indices(["2026-01-05", "2026-01-06"], period)


def test_scored_bars_reproduces_pair_bars_exactly() -> None:
    """Pairs and spreads share one scorer: pair bars equal scored_bars on the same inputs."""
    near = UNIT_CONTRACT
    far = UNIT_CONTRACT
    rows = [
        {
            "session_date": "2026-01-05",
            "near_close": 100.0,
            "far_close": 98.0,
            "near_volume": 120.0,
            "far_volume": 80.0,
        },
        {
            "session_date": "2026-01-06",
            "near_close": 101.0,
            "far_close": 97.0,
            "near_volume": 0.0,
            "far_volume": 50.0,
        },
    ]
    from moex_spread_lab.core.liquidity import liquidity_bars, pair_volume, scored_bars
    from moex_spread_lab.core.margin import contracts_margin

    bars = liquidity_bars(
        rows,
        near_contract=near,
        far_contract=far,
        initial_capital_rub=300_000.0,
        entry_volume_cap_percent=5.0,
        variant="kadane_log",
    )
    items = [
        (
            row["session_date"],
            pair_volume(row["near_volume"], row["far_volume"]),
            contracts_margin(near, far, row["near_close"], row["far_close"]),
        )
        for row in rows
    ]
    assert bars == scored_bars(
        items, initial_capital_rub=300_000.0, entry_volume_cap_percent=5.0, variant="kadane_log"
    )


def test_spread_bars_use_spread_volume_and_catalog_margin() -> None:
    from moex_spread_lab.core.liquidity import spread_liquidity_bars

    rows = [
        {"session_date": "2026-02-02", "spread_volume": 400.0, "margin": 20_000.0},
        {"session_date": "2026-02-03", "spread_volume": None, "margin": 20_000.0},
        {"session_date": "2026-02-04", "spread_volume": 50.0, "margin": None},
    ]
    bars = spread_liquidity_bars(
        rows, initial_capital_rub=300_000.0, entry_volume_cap_percent=5.0, variant="kadane_discrete"
    )
    assert [b.reference_position for b in bars] == [15, 15, 0]
    assert bars[0].score == 1.0  # 400 contracts >= 20 * 15 = 300 contracts threshold
    assert bars[1].score == -1.0  # missing spread volume is zero volume
    assert bars[2].score == -1.0  # unusable margin: Q_t = 0 fails the bar
    assert bars[0].ratio == 400.0 / 15


def test_spread_bars_never_read_leg_volumes() -> None:
    from moex_spread_lab.core.liquidity import liquidity_score, spread_liquidity_bars

    row = {
        "session_date": "2026-02-02",
        "spread_volume": 0.0,
        "near_volume": 900.0,
        "far_volume": 900.0,
        "margin": 20_000.0,
    }
    (bar,) = spread_liquidity_bars(
        [row], initial_capital_rub=300_000.0, entry_volume_cap_percent=5.0, variant="kadane_log"
    )
    assert bar.ratio == 0.0  # zero spread volume: the 900-contract legs are never read
    assert bar.reference_position == 15  # floor(300_000 / 20_000), margin from the row
    # The score is exactly the zero-volume score: had the 900-contract legs been read, the
    # score would be strongly positive instead.
    assert bar.score == pytest.approx(
        liquidity_score(0.0, 15, entry_volume_cap_percent=5.0, variant="kadane_log")
    )
    assert bar.score < 0
