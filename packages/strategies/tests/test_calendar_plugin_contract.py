from __future__ import annotations

from typing import Any

import pytest

from moex_spread_lab.core.contracts import EntryBandPoint, InstrumentContext, WindowSnapshot
from moex_spread_lab.core.universe import CALENDAR_UNIVERSE
from moex_spread_lab.strategies.calendar_eval import (
    CalendarMonthlyDefaults,
    CalendarStrategyPlugin,
)
from moex_spread_lab.strategies.registry import discover_strategies


def _band_rows(strategy_id: str) -> list[dict[str, Any]]:
    if strategy_id == "zscore_mean_reversion":
        return [
            {
                "date": f"2026-01-{day:02d}",
                "spread": float(day),
                "far": 100.0,
                "signal_eligible": True,
            }
            for day in range(1, 22)
        ]
    return [
        {
            "date": "2026-01-01",
            "spread": 10.0,
            "far": 100.0,
            "dev_pp": 2.0,
            "rate_price_per_pp": 0.5,
            "days_to_near_expiry": 30,
            "signal_eligible": True,
        }
    ]


@pytest.mark.parametrize(
    ("strategy_id", "expected_parameters"),
    (
        (
            "zscore_mean_reversion",
            {"window": 20, "entry_z": 2.0, "exit_z": 0.5},
        ),
        ("convergence_to_ruonia", {"threshold_pp": 1.0}),
    ),
)
def test_builtin_calendar_plugins_validate_parameters_and_compute_bands(
    strategy_id: str, expected_parameters: dict[str, int | float]
) -> None:
    plugin = discover_strategies().get(strategy_id)
    assert isinstance(plugin, CalendarStrategyPlugin)
    parameters = plugin.validate_parameters({})
    assert parameters == expected_parameters

    rows = _band_rows(strategy_id)
    bands = plugin.compute_entry_bands(rows, parameters, "next_close")
    assert len(bands) == len(rows)
    assert all(isinstance(point, EntryBandPoint) for point in bands)
    assert any(point.buy_level is not None or point.sell_level is not None for point in bands)


def test_monthly_parameter_defaults_are_an_optional_calendar_capability() -> None:
    registry = discover_strategies()
    zscore = registry.get("zscore_mean_reversion")
    ruonia = registry.get("convergence_to_ruonia")
    assert isinstance(zscore, CalendarMonthlyDefaults)
    assert zscore.monthly_defaults
    assert not isinstance(ruonia, CalendarMonthlyDefaults)

    context = InstrumentContext(universe=CALENDAR_UNIVERSE, monthly=True)
    assert zscore.validate_parameters({}, context)["window"] == 20
    assert ruonia.validate_parameters({}, context) == {"threshold_pp": 1.0}

    rows = tuple(
        {
            "date": f"2026-01-{day:02d}",
            "spread": float(day),
            "dividend_in_window": False,
            "days_to_near_expiry": 30,
            "signal_eligible": True,
            "entry_eligible": True,
            "exit_eligible": True,
        }
        for day in range(1, 4)
    )
    run = zscore.evaluate_intents(
        WindowSnapshot(
            universe=CALENDAR_UNIVERSE,
            pair="SRH7-SRK7",
            asset="SR",
            rows=rows,
            extra={"monthly": True},
        ),
        {},
        "next_close",
    )
    assert run.parameters["window"] == 20
