"""Plain half-even cent rounding helper (#506 Wave 3).

`round2` is the single mirror of the C `round2` (`rint(x*100)/100`): NaN/Inf
pass through, `-0.0` is preserved, ties go to even on the binary scaled value.
It diverges from `round(x, 2)` only on exact decimal tie representations
(at most 0.01 RUB), which the owner accepted for #506.
"""

from __future__ import annotations

import math
import random

import pytest

from moex_spread_lab.accounting.rounding import round2


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (0.125, 0.12),  # 12.5 exactly: ties-to-even -> 12
        (0.375, 0.38),  # 37.5 exactly: ties-to-even -> 38
        (0.625, 0.62),  # 62.5 exactly: ties-to-even -> 62
        (0.875, 0.88),  # 87.5 exactly: ties-to-even -> 88
        (1.125, 1.12),  # 112.5 exactly: ties-to-even -> 112
        (2.675, 2.68),  # 267.5 after scaling; round(x, 2) gives 2.67 (documented divergence)
        (-2.675, -2.68),
    ],
)
def test_round2_half_even_on_binary_scaled_ties(value: float, expected: float) -> None:
    assert round2(value) == expected


def test_round2_preserves_negative_zero() -> None:
    assert math.copysign(1.0, round2(-0.0)) == -1.0
    assert math.copysign(1.0, round2(-0.004)) == -1.0
    assert math.copysign(1.0, round2(-0.005)) == -1.0  # rint(-0.5) -> -0.0
    assert math.copysign(1.0, round2(0.004)) == 1.0


@pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf])
def test_round2_nonfinite_pass_through(value: float) -> None:
    result = round2(value)
    if math.isnan(value):
        assert math.isnan(result)
    else:
        assert result == value


def test_round2_matches_builtin_on_continuous_data() -> None:
    """No divergence from round(x, 2) on seeded continuous data (ties measure zero)."""
    random.seed(3)
    values = [random.gauss(0, 1000) for _ in range(50_000)]
    assert all(round2(v) == round(v, 2) for v in values)


def test_round2_documented_tie_divergence_is_within_one_cent() -> None:
    value = 2.675
    assert abs(round2(value) - round(value, 2)) == pytest.approx(0.01)
