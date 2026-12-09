from __future__ import annotations

from fractions import Fraction

import pytest

from moex_spread_lab.accounting.volume_cap import (
    reference_volume,
    reference_volume_and_source,
    volume_cap_quantity,
)
from moex_spread_lab.core.constants import SIZING_QUANTITY_CEILING


@pytest.mark.parametrize(
    ("row", "expected", "source"),
    [
        ({"spread_volume": 80, "near_volume": 100, "far_volume": 90}, 90.0, "legs"),
        ({"spread_volume": 120, "near_volume": 100, "far_volume": 90}, 120.0, "native"),
        ({"spread_volume": 80, "near_volume": 100, "far_volume": 0}, 80.0, "native"),
        ({"spread_volume": 0, "near_volume": 100, "far_volume": 90}, 90.0, "legs"),
        ({"spread_volume": 0, "near_volume": 100, "far_volume": 0}, None, None),
        ({"spread_volume": None, "near_volume": None, "far_volume": None}, None, None),
    ],
)
def test_reference_volume_requires_a_complete_leg_pair(row, expected, source) -> None:
    assert reference_volume(row) == expected
    assert reference_volume_and_source(row) == (expected, source)


def test_real_scalars_are_normalized_at_the_boundary() -> None:
    row = {"near_volume": Fraction(100), "far_volume": Fraction(80)}
    assert reference_volume_and_source(row) == (80.0, "legs")
    assert volume_cap_quantity(row, 5.0) == 4


@pytest.mark.parametrize(
    ("volume", "percent", "expected"),
    [
        (11_000, 0.7, 77),
        (3_000, 33.3, 999),
        (1_000, 0.29, 2),
        (100, 0.0, 0),
    ],
)
def test_cap_uses_exact_decimal_arithmetic(volume, percent, expected) -> None:
    row = {"near_volume": volume, "far_volume": volume}
    assert volume_cap_quantity(row, percent) == expected


def test_cap_is_bounded_before_int32_packing() -> None:
    row = {"near_volume": 3_000_000_000, "far_volume": 3_000_000_000}
    assert volume_cap_quantity(row, 100.0) == SIZING_QUANTITY_CEILING
