"""Precompiled hourly row keys share strings without changing the row contract."""

import pytest

from moex_spread_lab.strategies.calendar.h1_windows import _H1_ROW_KEYS
from moex_spread_lab.strategies.calendar_eval import row_dict


def test_compiled_hourly_keys_preserve_values_order_and_string_identity():
    values = tuple(range(len(_H1_ROW_KEYS)))
    original = row_dict(" ".join(_H1_ROW_KEYS), values)
    first = row_dict(_H1_ROW_KEYS, values)
    second = row_dict(_H1_ROW_KEYS, values)
    assert list(first.items()) == list(original.items())
    assert first == second
    assert first is not second
    assert len(first) == len(_H1_ROW_KEYS)
    for expected, left, right in zip(_H1_ROW_KEYS, first, second, strict=True):
        assert left is expected
        assert right is expected


@pytest.mark.parametrize("keys", ["date close", ("date", "close")])
@pytest.mark.parametrize("values", [(), (1,), (1, 2, 3)])
def test_compiled_keys_retain_strict_length_validation(keys, values):
    with pytest.raises(ValueError):
        row_dict(keys, values)


def test_string_row_keys_remain_compatible():
    assert row_dict("  date   close  ", ("2026-01-01", None)) == {
        "date": "2026-01-01",
        "close": None,
    }
