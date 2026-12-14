from __future__ import annotations

from collections.abc import Sequence
from datetime import date, timedelta

import pytest

from moex_spread_lab.core.contracts import InstrumentContext
from moex_spread_lab.core.universe import CALENDAR_UNIVERSE
from moex_spread_lab.core.w0 import W0Error
from moex_spread_lab.strategies.calendar_zscore.engine import (
    _compute_sample_z_py,
    compute_calendar_zscore_entry_bands,
)
from moex_spread_lab.strategies.calendar_zscore.plugin import PLUGIN as CALENDAR_PLUGIN
from moex_spread_lab.strategies.pair_mean_reversion.engine import compute_pair_entry_bands
from moex_spread_lab.strategies.pair_mean_reversion.fast_scan import (
    BaselineParams,
    compute_rolling_z,
    repeated_intents_scan,
)
from moex_spread_lab.strategies.pair_mean_reversion.plugin import PLUGIN as PAIR_PLUGIN


@pytest.mark.parametrize(
    ("plugin", "window_name", "default_window"),
    ((PAIR_PLUGIN, "lookback", 20), (CALENDAR_PLUGIN, "window", 20)),
)
def test_mean_reversion_schemas_accept_signed_exit_and_expanding_window(
    plugin, window_name: str, default_window: int
) -> None:
    specs = {spec.name: spec for spec in plugin.parameter_schema()}
    window = specs[window_name]
    exit_z = specs["exit_z"]
    entry_z = specs["entry_z"]
    assert (window.min_value, window.max_value, window.step, window.default) == (
        0,
        80,
        1,
        default_window,
    )
    assert (entry_z.min_value, entry_z.max_value, entry_z.step, entry_z.default) == (
        0.5,
        5.0,
        0.1,
        2.0,
    )
    assert (exit_z.min_value, exit_z.max_value, exit_z.step, exit_z.default) == (
        -4.0,
        4.0,
        0.1,
        0.5,
    )

    for threshold in (-4.0, 0.0, 4.0):
        params = plugin.validate_parameters({window_name: 0, "entry_z": 5.0, "exit_z": threshold})
        assert params[window_name] == 0
        assert params["entry_z"] == 5.0
        assert params["exit_z"] == threshold

    for params in (
        {window_name: 0, "entry_z": 4.0, "exit_z": -4.0},
        {window_name: 0, "entry_z": 4.0, "exit_z": 4.0},
        {window_name: 3, "entry_z": 2.0, "exit_z": -2.0},
    ):
        with pytest.raises(W0Error, match="Порог выхода"):
            plugin.validate_parameters(params)

    for threshold in (-4.1, 4.1):
        with pytest.raises(W0Error, match="exit_z"):
            plugin.validate_parameters({"entry_z": 5.0, "exit_z": threshold})
    with pytest.raises(W0Error, match="0 или не менее 2"):
        plugin.validate_parameters({window_name: 1, "entry_z": 5.0, "exit_z": 0.5})


def test_mean_reversion_defaults_match_pair_reference() -> None:
    pair_defaults = {"lookback": 20, "entry_z": 2.0, "exit_z": 0.5}
    calendar_defaults = {"window": 20, "entry_z": 2.0, "exit_z": 0.5}
    assert PAIR_PLUGIN.validate_parameters({}) == pair_defaults
    assert CALENDAR_PLUGIN.validate_parameters({}) == calendar_defaults
    assert (
        CALENDAR_PLUGIN.validate_parameters(
            {}, InstrumentContext(universe=CALENDAR_UNIVERSE, monthly=True)
        )
        == calendar_defaults
    )


def _pair_rows(count: int) -> list[dict[str, object]]:
    return [
        {
            "date": (date(2026, 1, 1) + timedelta(days=index)).isoformat(),
            "near_open": 100.0 + index,
            "far_open": 100.0,
            "near_close": 100.0 + index,
            "far_close": 100.0,
        }
        for index in range(count)
    ]


def test_pair_expanding_z_is_prior_only_warms_up_and_respects_delay() -> None:
    values = [0.0, 2.0, 4.0, 10.0]
    zero_delay = compute_rolling_z(values, 0, 0)
    delayed = compute_rolling_z(values, 0, 1)
    assert zero_delay[:2] == [None, None]
    assert zero_delay[2] == 3.0
    assert delayed == [None, None, None, 3.0]
    assert compute_rolling_z(values[:3], 0, 0)[2] == zero_delay[2]
    assert compute_rolling_z([5.0, 5.0, 5.0, 5.0], 0, 0) == [None] * 4


def test_pair_expanding_z_uses_only_eligible_past_rows_when_gapped() -> None:
    assert compute_rolling_z([0.0, 100.0, 2.0, 4.0], 0, 0, [True, False, True, True]) == [
        None,
        None,
        None,
        3.0,
    ]


def test_calendar_expanding_z_uses_prior_sample_history_and_resets_on_gaps() -> None:
    values = [0.0, 2.0, 4.0, 100.0, 10.0, 12.0, 14.0]
    rows = [{"spread": value, "signal_eligible": index != 3} for index, value in enumerate(values)]
    z = _compute_sample_z_py(rows, 0, include_current=True)
    assert all(value != value for value in z[:2])
    assert z[2] == pytest.approx((4.0 - 1.0) / 2**0.5)
    assert all(value != value for value in z[3:6])
    assert z[6] == pytest.approx((14.0 - 11.0) / 2**0.5)
    assert _compute_sample_z_py(rows[:3], 0, include_current=False)[2] == z[2]


def test_calendar_expanding_entry_bands_exclude_current_signal_bar() -> None:
    series = [
        {
            "date": f"2026-01-0{index + 1}",
            "spread": value,
            "far": 100.0,
            "dividend_in_window": False,
            "point_value_rub": 1.0,
        }
        for index, value in enumerate((0.0, 2.0, 4.0, 10.0))
    ]
    bands = compute_calendar_zscore_entry_bands(
        series, {"window": 0, "entry_z": 1.0}, "reference_same_bar"
    )
    assert [band.buy_level for band in bands[:2]] == [None, None]
    assert bands[2].buy_level == pytest.approx(1.0 - 2**0.5)
    assert bands[2].sell_level == pytest.approx(1.0 + 2**0.5)
    extended = compute_calendar_zscore_entry_bands(
        [*series, {**series[-1], "date": "2026-01-05", "spread": 999.0}],
        {"window": 0, "entry_z": 1.0},
        "reference_same_bar",
    )
    assert extended[2] == bands[2]


def test_pair_expanding_entry_bands_exclude_current_signal_bar() -> None:
    series = [
        {"date": f"2026-01-0{index + 1}", "spread": value, "far": 100.0}
        for index, value in enumerate((0.0, 2.0, 4.0, 10.0))
    ]
    bands = compute_pair_entry_bands(series, {"lookback": 0, "entry_z": 1.0}, "next_close")
    assert [band.buy_level for band in bands[:2]] == [None, None]
    assert bands[2].buy_level == 0.0
    assert bands[2].sell_level == 2.0
    extended = compute_pair_entry_bands(
        [*series, {"date": "2026-01-05", "spread": 999.0, "far": 100.0}],
        {"lookback": 0, "entry_z": 1.0},
        "next_close",
    )
    assert extended[2] == bands[2]


def _pair_intent_scan(z_values: Sequence[float | None], exit_z: float) -> list[dict[str, object]]:
    params = BaselineParams(
        lookback=2,
        entry_z=3.0,
        exit_z=exit_z,
        decision_delay_bars=0,
        fill="close",
        sizing_intents=True,
        metrics_only=True,
        precomputed_z=list(z_values),
        decision_start=0,
    )
    return repeated_intents_scan(_pair_rows(len(z_values)), params, 1.0, 1.0, 1.0)["trades"]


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
def test_pair_intents_use_signed_directional_and_zero_crossing_exits(
    z_values: list[float], exit_z: float
) -> None:
    trades = _pair_intent_scan(z_values, exit_z)
    assert len(trades) == 1
    assert trades[0]["exit_date"] == "2026-01-03"
