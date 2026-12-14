"""Focused C99 `_fastcore` export inventory and Python-fallback parity tests."""

from __future__ import annotations

import json
import math
import os
from array import array
from datetime import date, timedelta
from unittest.mock import patch

import pytest

from moex_spread_lab.core._fastcore_loader import load_fastcore
from moex_spread_lab.strategies.calendar_ruonia.engine import convergence_trades
from moex_spread_lab.strategies.calendar_zscore.engine import (
    _compute_sample_z_py,
    zscore_trades,
)
from moex_spread_lab.strategies.pair_mean_reversion import fast_scan
from moex_spread_lab.strategies.pair_mean_reversion.fast_scan import (
    BaselineParams,
    _repeated_intent_tuples,
)

# The gate compares these keys to FastCoreMethods and verifies that every named
# test exists, so a new C export cannot silently miss the Python parity suite.
FASTCORE_EXPORT_PARITY_TESTS = {
    "compute_rolling_z": "packages/proof/tests/test_perf_equivalence_full.py::ProofPerfEquivalenceFastcoreTests.test_fastcore_c_matches_python_fallback_bit_for_bit",
    "calendar_sample_z": "packages/proof/tests/test_fastcore_parity.py::test_calendar_zscore_matches_python_fallback",
    "calendar_zscore_scan": "packages/proof/tests/test_fastcore_parity.py::test_calendar_zscore_matches_python_fallback",
    "calendar_convergence_scan": "packages/proof/tests/test_fastcore_parity.py::test_calendar_convergence_matches_python_fallback",
    "clean_obj": "packages/proof/tests/test_perf_equivalence_full.py::ProofPerfEquivalenceFastcoreTests.test_fastcore_c_matches_python_fallback_bit_for_bit",
    "mean_reversion_scan": "packages/proof/tests/test_perf_equivalence_full.py::ProofPerfEquivalenceFastcoreTests.test_fastcore_c_matches_python_fallback_bit_for_bit",
    "size_proof_metrics": "packages/proof/tests/test_perf_equivalence_full.py::ProofPerfEquivalenceFastcoreTests.test_fastcore_c_matches_python_fallback_bit_for_bit",
}


def _canon(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _compare_native_to_fallback(call):
    assert load_fastcore() is not None, "_fastcore extension must load for native parity tests"
    with patch.dict(os.environ, {}, clear=False):
        os.environ.pop("MOEX_PROOF_DISABLE_C", None)
        native = call()
    with patch.dict(os.environ, {"MOEX_PROOF_DISABLE_C": "1"}, clear=False):
        assert load_fastcore() is None
        fallback = call()
    assert _canon(native) == _canon(fallback)
    return native


def _calendar_rows() -> list[dict[str, object]]:
    spreads = [0.0, 1.0, 3.0, 1.0, -2.0, 0.0, 4.0, 1.0, -3.0, -1.0, 2.0, 5.0]
    deviations = [0.0, 1.5, 2.0, -1.5, -2.0, 0.0, 2.5, -2.5, 1.0, -2.0, 2.0, 0.0]
    return [
        {
            "date": (date(2026, 1, 1) + timedelta(days=index)).isoformat(),
            "spread": spread,
            "open_spread": spread + 0.01,
            "dev_pp": deviation,
            "days_to_near_expiry": 18 - index,
            "dividend_in_window": False,
            "signal_eligible": index != 4,
        }
        for index, (spread, deviation) in enumerate(zip(spreads, deviations, strict=True))
    ]


def test_fastcore_exports_remain_in_parity_inventory():
    fastcore = load_fastcore()
    assert fastcore is not None, (
        "_fastcore extension should build and load when compiler is available"
    )
    missing = [
        name for name in FASTCORE_EXPORT_PARITY_TESTS if not callable(getattr(fastcore, name, None))
    ]
    assert not missing, f"Missing _fastcore exports: {missing}"


def test_calendar_zscore_matches_python_fallback():
    rows = _calendar_rows()
    result = _compare_native_to_fallback(
        lambda: zscore_trades(
            rows,
            delay=1,
            fill="open",
            entry_z=0.7,
            exit_z=0.2,
            window=3,
            max_hold_days=5,
            close_before=2,
            skip_dividend_windows=False,
            close_at_end=True,
        )
    )
    assert result, "fixture should exercise at least one calendar z-score trade"


@pytest.mark.parametrize("include_current", [False, True])
@pytest.mark.parametrize("window", [2, 3, 60])
@pytest.mark.parametrize("value", [0.1, 12.34, 1234.5678])
def test_calendar_sample_z_constant_window_zero_std(value, window, include_current):
    """A constant window must give exactly std==0 (z==NaN) in both implementations.

    The shifted two-pass keeps the shift exact, so the deviator sum is exactly
    zero; before Wave 1 only the double-double path and `statistics` were exact.
    """
    assert load_fastcore() is not None, "_fastcore extension must load for native parity tests"
    length = 80
    spreads = array("d", [value] * length)
    elig = array("B", [1] * length)
    pref = array("i", [0] * (length + 1))
    for i in range(length):
        pref[i + 1] = pref[i] + 1
    native = load_fastcore().calendar_sample_z(spreads, elig, pref, window, include_current)
    first = window - (1 if include_current else 0)
    assert all(math.isnan(v) for v in native[first:]), "constant window must give z==NaN (std==0)"
    rows = [{"spread": value, "signal_eligible": True} for _ in range(length)]
    fallback = _compute_sample_z_py(rows, window, include_current)
    assert all(math.isnan(v) for v in fallback[first:]), "constant window must give z==NaN (std==0)"


@pytest.mark.parametrize("value", [10.5, 0.1, 12.34])
def test_pair_rolling_z_constant_window_zero_std(value):
    """Constant windows must give z None (std exactly 0) on every pair-z path.

    Covers the binary-exact (10.5) and non-binary (0.1, 12.34) cases for the C
    kernel, the pure-Python fallback and the vol-gaps path (#506 Wave 2).
    """
    assert load_fastcore() is not None, "_fastcore extension must load for native parity tests"
    length, lookback, delay = 80, 20, 1
    ticks = [value] * length
    native = load_fastcore().compute_rolling_z(ticks, lookback, delay)
    assert all(v is None for v in native[lookback + delay :]), (
        "constant window must give z None (std==0)"
    )
    with patch.object(fast_scan, "load_fastcore", return_value=None):
        fallback = fast_scan.compute_rolling_z(ticks, lookback, delay)
        gaps = fast_scan.compute_rolling_z(ticks, lookback, delay, vol_ok=[True] * length)
    assert all(v is None for v in fallback[lookback + delay :]), (
        "constant window must give z None (std==0)"
    )
    assert all(v is None for v in gaps[lookback:]), "constant window must give z None (std==0)"


@pytest.mark.parametrize("delay", [0, 1])
def test_pair_expanding_z_matches_python_fallback_with_eligible_gaps(delay):
    fastcore = load_fastcore()
    assert fastcore is not None
    ticks = [0.0, 2.0, 100.0, 4.0, 10.0]
    eligible = [True, True, False, True, True]
    native = fastcore.compute_rolling_z(ticks, 0, delay, eligible)
    with patch.object(fast_scan, "load_fastcore", return_value=None):
        fallback = fast_scan.compute_rolling_z(ticks, 0, delay, eligible)
    assert native == fallback
    assert native[3 + delay] == pytest.approx(3.0)
    assert fastcore.compute_rolling_z([5.0] * 5, 0, 0) == [None] * 5
    prefix = fastcore.compute_rolling_z(ticks[:4], 0, 0, eligible[:4])
    assert prefix[3] == fastcore.compute_rolling_z(ticks, 0, 0, eligible)[3]


@pytest.mark.parametrize("include_current", [False, True])
def test_calendar_expanding_sample_z_native_matches_python(include_current):
    fastcore = load_fastcore()
    assert fastcore is not None
    rows = _calendar_rows()
    spreads = array("d", [float(row["spread"]) for row in rows])
    eligible = array("B", [int(bool(row["signal_eligible"])) for row in rows])
    prefix = array("i", [0])
    for flag in eligible:
        prefix.append(prefix[-1] + flag)
    native = fastcore.calendar_sample_z(spreads, eligible, prefix, 0, include_current)
    fallback = _compute_sample_z_py(rows, 0, include_current)
    for actual, expected in zip(native, fallback, strict=True):
        assert (math.isnan(actual) and math.isnan(expected)) or actual == pytest.approx(expected)
    assert all(math.isnan(value) for value in native[:2])
    assert math.isnan(native[4])
    assert _compute_sample_z_py(rows[:3], 0, include_current)[2] == fallback[2]


def test_pair_signed_exit_scan_matches_python_fallback():
    fastcore = load_fastcore()
    assert fastcore is not None
    z_values = [3.0, 2.0, -2.0]
    rows = [
        {
            "date": (date(2026, 1, 1) + timedelta(days=index)).isoformat(),
            "near_close": 100.0,
            "far_close": 100.0,
        }
        for index in range(len(z_values))
    ]
    params = BaselineParams(
        lookback=2,
        entry_z=3.0,
        exit_z=-2.0,
        decision_delay_bars=0,
        fill="close",
        sizing_intents=True,
        metrics_only=True,
        precomputed_z=z_values,
        decision_start=0,
    )
    fallback, _ = _repeated_intent_tuples(rows, params)
    native, _ = fastcore.mean_reversion_scan(z_values, len(rows), 2, 0, 3.0, -2.0, False, 0)
    assert native == fallback
    assert native[0][1] == 2


def _cached_calendar_exit(z_values, exit_z):
    rows = [
        {
            "date": (date(2026, 1, 1) + timedelta(days=index)).isoformat(),
            "spread": float(value),
            "open_spread": float(value),
            "days_to_near_expiry": 30,
            "dividend_in_window": False,
            "signal_eligible": True,
            "entry_eligible": True,
            "exit_eligible": True,
        }
        for index, value in enumerate(z_values)
    ]
    cache = {("contract", 0, True): array("d", z_values)}
    return zscore_trades(
        rows,
        delay=0,
        fill="close",
        entry_z=3.0,
        exit_z=exit_z,
        window=0,
        max_hold_days=30,
        close_before=0,
        skip_dividend_windows=False,
        close_at_end=True,
        z_cache=cache,
        z_cache_key="contract",
    )


@pytest.mark.parametrize(
    ("z_values", "exit_z"),
    (
        ([3.0, 2.0, -2.0], -2.0),
        ([-3.0, -2.0, 2.0], -2.0),
        ([3.0, 1.0, -0.1], 0.0),
        ([-3.0, -1.0, 0.1], 0.0),
        ([3.0, 1.0, 0.2], 0.5),
    ),
)
def test_calendar_signed_and_zero_crossing_exits_match_python_fallback(z_values, exit_z):
    trades = _compare_native_to_fallback(lambda: _cached_calendar_exit(z_values, exit_z))
    assert len(trades) == 1
    assert trades[0]["exit"]["date"] == "2026-01-03"
    assert trades[0]["reason"] == "z_reverted"


def test_calendar_convergence_matches_python_fallback():
    rows = [
        {**row, "days_to_near_expiry": 12 - index} for index, row in enumerate(_calendar_rows())
    ]
    result = _compare_native_to_fallback(
        lambda: convergence_trades(
            rows,
            threshold=1.0,
            delay=1,
            fill="open",
            exit_days=3,
            close_at_end=True,
        )
    )
    assert result, "fixture should exercise at least one convergence trade"


def test_calendar_scans_match_python_fallback_open_at_end_and_final_row_entry():
    rows = [
        {**row, "days_to_near_expiry": 20 - index, "dev_pp": 0.1}
        for index, row in enumerate(_calendar_rows()[:5])
    ]
    rows[-2]["dev_pp"] = 3.5
    rows[-2]["spread"] = 900.0
    for close_flag in (False, True):
        conv_res = _compare_native_to_fallback(
            lambda flag=close_flag: convergence_trades(
                rows, threshold=1.0, delay=1, fill="open", exit_days=2, close_at_end=flag
            )
        )
        z_res = _compare_native_to_fallback(
            lambda flag=close_flag: zscore_trades(
                rows,
                delay=1,
                fill="open",
                entry_z=1.0,
                exit_z=0.1,
                window=2,
                max_hold_days=30,
                close_before=2,
                skip_dividend_windows=False,
                close_at_end=flag,
            )
        )
        assert bool(conv_res) is close_flag
        assert bool(z_res) is close_flag
