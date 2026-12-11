"""Metrics on the liquid window [L,R]: account start, annualized return, traffic lights (#602).

The fixture has no hourly candles. The 1h liquidity test therefore stands in the hourly
rows with the daily rows; it checks the route wiring and session-date mapping only.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from moex_spread_lab.core.liquidity import LiquidSubPeriod
from moex_spread_lab.core.settings import save_settings
from moex_spread_lab.proof import pair_route, proof_kernel
from moex_spread_lab.proof.proof_search import research_run
from moex_spread_lab.proof.service import ProofService
from proof_fixtures import PAIR, fixture

FIRST, LAST = 10, 40
HUGE_CAPITAL = 10_000_000.0


@pytest.fixture
def root(tmp_path: Path) -> Iterator[Path]:
    fixture(tmp_path)
    yield tmp_path


def _period_from(series_dates: list[str]) -> LiquidSubPeriod:
    return LiquidSubPeriod(
        variant="kadane_discrete",
        first_index=FIRST,
        last_index=LAST,
        first_session=series_dates[FIRST],
        last_session=series_dates[LAST],
        score=float(LAST - FIRST + 1),
    )


def _full_dates(root: Path) -> list[str]:
    """Session dates of the full-history run. Call before any spy is installed."""
    base = research_run(ProofService(root), PAIR, optimize=False, include_plateau=False)
    return [row["date"] for row in base["series"]]


def _cut_run(
    root: Path, dates: list[str], *, include_plateau: bool = False, **settings: Any
) -> dict[str, Any]:
    """The same pair with [L,R] = rows FIRST..LAST of the full history."""
    save_settings(root, {"liquidity_period": "kadane_discrete", **settings})
    with (
        patch(
            "moex_spread_lab.proof.liquid_window.liquid_sub_period",
            side_effect=lambda bars, variant: _period_from(dates),
        ),
        patch("moex_spread_lab.proof.liquid_window.warmup_bars", return_value=0),
    ):
        return research_run(
            ProofService(root), PAIR, optimize=False, include_plateau=include_plateau
        )


def test_account_starts_at_L_with_initial_capital(root: Path) -> None:
    dates = _full_dates(root)
    res = _cut_run(root, dates, initial_capital_rub=HUGE_CAPITAL)
    first = res["ledger"][0]
    assert first["date"] == dates[FIRST]
    # No P&L from before L: the first account value is the starting capital plus what happened on L.
    assert first["cumulative_net_rub"] == pytest.approx(first["account_value_rub"] - HUGE_CAPITAL)
    assert abs(first["account_value_rub"] - HUGE_CAPITAL) < HUGE_CAPITAL * 0.01


def test_annualized_return_is_the_closed_form_over_L_to_R(root: Path) -> None:
    # Huge capital keeps the account out of cash shortfall, so the plain wealth path applies.
    dates = _full_dates(root)
    res = _cut_run(root, dates, initial_capital_rub=HUGE_CAPITAL)
    assert res["evaluation"]["account_checks"]["cash_shortfall_rows"] == 0
    rows = res["ledger"]
    v_start, v_end = rows[0]["account_value_rub"], rows[-1]["account_value_rub"]
    days = (date.fromisoformat(dates[LAST]) - date.fromisoformat(dates[FIRST])).days
    expected = 100 * ((v_end / v_start) ** (365 / days) - 1)
    result = res["evaluation"]["result"]
    assert result["calendar_days"] == days
    assert result["strategy_annualized_pct"] == pytest.approx(expected, rel=1e-9)


def test_traffic_lights_measure_only_inside_L_to_R(root: Path) -> None:
    windows: list[tuple[str, str]] = []
    real_measure = proof_kernel._measure

    def spy(proof: Any, marks: Any, split: Any, settings: Any) -> Any:
        windows.append((split.training[0], split.training[-1]))
        return real_measure(proof, marks, split, settings)

    dates = _full_dates(root)
    with patch.object(proof_kernel, "_measure", side_effect=spy):
        res = _cut_run(root, dates, include_plateau=True)
    plateau = res["plateau"]
    assert plateau["basis"] == "training"
    assert any(field.get("score") is not None for field in plateau["fields"].values()), plateau
    assert windows, "the lamps must have measured at least one training window"
    for first, last in windows:
        assert dates[FIRST] <= first <= last <= dates[LAST]
    # The lamps cover the whole window, not a sub-slice of it.
    assert min(first for first, _ in windows) == dates[FIRST]
    assert max(last for _, last in windows) == dates[LAST]


def test_hourly_liquidity_on_daily_route_keeps_L_to_R(root: Path) -> None:
    # Stand-in: the fixture has no hourly candles, so every timeframe reads the daily rows.
    original = pair_route.pair_price_inputs

    def daily_rows_for_any_timeframe(
        inputs: Any, pair: Any, funding: Any, timeframe: str = "1d"
    ) -> Any:
        return original(inputs, pair, funding, timeframe="1d")

    windows: list[tuple[str, str]] = []
    real_measure = proof_kernel._measure

    def spy(proof: Any, marks: Any, split: Any, settings: Any) -> Any:
        windows.append((split.training[0], split.training[-1]))
        return real_measure(proof, marks, split, settings)

    dates = _full_dates(root)
    with (
        patch.object(pair_route, "pair_price_inputs", side_effect=daily_rows_for_any_timeframe),
        patch.object(proof_kernel, "_measure", side_effect=spy),
    ):
        res = _cut_run(root, dates, include_plateau=True, liquidity_timeframe="1h")
    window = res["provenance"]["liquid_window"]
    assert window["liquidity_timeframe"] == "1h"
    assert window["first_session"] == dates[FIRST]
    assert window["last_session"] == dates[LAST]
    assert res["ledger"][0]["date"] == dates[FIRST]
    assert res["ledger"][-1]["date"] == dates[LAST]
    assert windows
    for first, last in windows:
        assert dates[FIRST] <= first <= last <= dates[LAST]
    assert min(first for first, _ in windows) == dates[FIRST]
    assert max(last for _, last in windows) == dates[LAST]
