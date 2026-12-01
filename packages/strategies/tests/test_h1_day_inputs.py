"""Daily H1 context is causal and local; prices and liquidity still advance per bar."""

from datetime import date

import pytest

from moex_spread_lab.core.w0 import canonical_bytes
from moex_spread_lab.strategies.calendar import h1_windows


def _state(native=False):
    stamps = [f"2026-01-{day}T{hour}:00:00" for day in ("05", "06") for hour in ("10", "11")]
    near = {
        s: {"close": 100.0 + i, "open": 99.0 + i, "volume": (10, 20)[i % 2]}
        for i, s in enumerate(stamps)
    }
    far = {
        s: {"close": 110.0 + i, "open": 109.0 + i, "volume": (20, 5)[i % 2]}
        for i, s in enumerate(stamps)
    }
    source = {
        s: {"close": 10.0 + i, "open": 9.0 + i, "volume": (3, 5)[i % 2]}
        for i, s in enumerate(stamps)
    }
    days = ["2026-01-02", "2026-01-05", "2026-01-06"]
    return h1_windows._H1BuildState(
        is_native=native,
        source_rows=source,
        near_rows=near,
        far_rows=far,
        gate=5 if native else 15,
        terms={"mult": 10},
        config={"convergence": True},
        expiry_date=date(2026, 3, 19),
        dividend=1,
        ruonia_dates=days,
        rates=dict(zip(days, (0.1, 0.2, 99), strict=True)),
        benchmark_dates=days,
        fx_name="FX",
        fx_dates=days,
        fx_values=dict(zip(days, (2.0, 3.0, 999.0), strict=True)),
    )


@pytest.mark.parametrize("native", [False, True])
def test_daily_inputs_match_uncached_rows_and_preserve_bar_liquidity(native, monkeypatch):
    state, reference = _state(native), _state(native)
    calls = []
    original = h1_windows.asof_before

    def tracked(days, values, day):
        calls.append(day)
        return original(days, values, day)

    monkeypatch.setattr(h1_windows, "asof_before", tracked)
    rows = [h1_windows._build_single_h1_row(state, stamp) for stamp in state.near_rows]
    assert calls == ["2026-01-05"] * 2 + ["2026-01-06"] * 2
    assert len(state.day_inputs) == 2
    expected = []
    for stamp in reference.near_rows:
        reference.day_inputs.clear()
        expected.append(h1_windows._build_single_h1_row(reference, stamp))
    assert canonical_bytes(rows) == canonical_bytes(expected)
    for row, previous_day, multiplier, rate in zip(
        rows,
        ["2026-01-02"] * 2 + ["2026-01-05"] * 2,
        (20, 20, 30, 30),
        (0.1, 0.1, 0.2, 0.2),
        strict=True,
    ):
        assert row["benchmark_mark_date"] == previous_day
        assert row["fx_rate_date"] == previous_day
        assert row["ruonia_rate_date"] == previous_day
        assert row["ruonia_rate"] == rate
        assert row["mult"] == multiplier
        assert (
            row["days_to_near_expiry"]
            == (state.expiry_date - date.fromisoformat(row["session_date"])).days
        )
    assert rows[0]["near_close"] != rows[1]["near_close"]
    assert [r["liquidity_cumulative"] for r in rows] == (
        [3, 8, 3, 8] if native else [10, 25, 10, 25]
    )
    assert [r["liquidity_cumulative_before"] for r in rows] == (
        [0, 3, 0, 3] if native else [0, 10, 0, 10]
    )
    assert [r["volume_eligible"] for r in rows] == [False, True, False, True]


@pytest.mark.parametrize("missing", ["fx", "benchmark"])
def test_missing_prior_daily_evidence_does_not_advance_liquidity(missing):
    state = _state()
    if missing == "fx":
        state.fx_dates = ["2026-01-05"]
    else:
        state.benchmark_dates = ["2026-01-05"]
    assert h1_windows._build_single_h1_row(state, "2026-01-05T10:00:00") is None
    assert state.day_inputs == {}
    assert not state.cum_near and not state.cum_far and not state.prev_bar_vol


def test_context_does_not_leak_to_another_window():
    first, second = _state(), _state()
    second.fx_values["2026-01-02"] = 4
    stamp = "2026-01-05T10:00:00"
    assert h1_windows._build_single_h1_row(first, stamp)["mult"] == 20
    assert h1_windows._build_single_h1_row(second, stamp)["mult"] == 40
