"""End-to-end liquid sub-period on the pair proof route (issue #602).

The synthetic pair workspace has 55 sessions, all liquid, so Kadane would select the
whole history. Tests that need a real cut patch only the Kadane period selection; the
warmup and length rules, the cut, the account start and the evaluation split run for real.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from moex_spread_lab.core.liquidity import LiquidityUnavailableError, LiquidSubPeriod
from moex_spread_lab.core.settings import save_settings
from moex_spread_lab.proof.proof_search import research_run
from moex_spread_lab.proof.service import ProofService
from proof_fixtures import PAIR, fixture

FIRST, LAST = 10, 40


@pytest.fixture
def root(tmp_path: Path) -> Iterator[Path]:
    fixture(tmp_path)
    yield tmp_path


def _run(root: Path) -> dict[str, Any]:
    return research_run(ProofService(root), PAIR, optimize=False, include_plateau=False)


def _period_from(series_dates: list[str]) -> LiquidSubPeriod:
    return LiquidSubPeriod(
        variant="kadane_discrete",
        first_index=FIRST,
        last_index=LAST,
        first_session=series_dates[FIRST],
        last_session=series_dates[LAST],
        score=float(LAST - FIRST + 1),
    )


def test_full_setting_is_the_unchanged_full_history(root: Path) -> None:
    base = _run(root)
    assert "liquid_window" not in base["provenance"]
    assert len(base["series"]) == 55


def test_too_short_warmup_is_a_hard_error_not_a_fallback(root: Path) -> None:
    # Kadane starts at the first session here, so no bar exists before L for warmup.
    save_settings(root, {"liquidity_period": "kadane_discrete"})
    with pytest.raises(LiquidityUnavailableError, match="indicators need 80"):
        _run(root)


def test_cut_window_bounds_series_ledger_trades_and_evaluation(root: Path) -> None:
    base = _run(root)
    dates = [row["date"] for row in base["series"]]
    save_settings(root, {"liquidity_period": "kadane_discrete"})
    with (
        patch(
            "moex_spread_lab.proof.liquid_window.liquid_sub_period",
            side_effect=lambda bars, variant: _period_from(dates),
        ),
        patch("moex_spread_lab.proof.liquid_window.warmup_bars", return_value=0),
    ):
        res = _run(root)

    window = res["provenance"]["liquid_window"]
    assert window["first_session"] == dates[FIRST]
    assert window["last_session"] == dates[LAST]
    series_dates = [row["date"] for row in res["series"]]
    assert series_dates[0] == dates[FIRST]
    assert series_dates[-1] == dates[LAST]
    assert res["ledger"][0]["date"] == dates[FIRST]
    assert res["ledger"][-1]["date"] == dates[LAST]
    assert res["trades"], "the cut window should still contain trades"
    for trade in res["trades"]:
        assert dates[FIRST] <= trade["entry"]["date"][:10] <= dates[LAST]
        assert dates[FIRST] <= trade["exit"]["date"][:10] <= dates[LAST]
    assert res["evaluation"]["periods"]["training"] == [dates[FIRST], dates[LAST]]
    # Every LQDT benchmark mark used by the metrics is taken inside [L, R].
    for row in res["ledger"]:
        mark = (row.get("benchmark_mark_date") or row["date"])[:10]
        assert dates[FIRST] <= mark <= dates[LAST]
    assert len(res["series"]) < len(base["series"])
    # Annualization spans the liquid window's own dated range, not the full history.
    span = date.fromisoformat(dates[LAST]) - date.fromisoformat(dates[FIRST])
    assert res["evaluation"]["result"]["calendar_days"] == span.days


def test_liquid_setting_changes_run_identity_and_is_deterministic(root: Path) -> None:
    base = _run(root)
    dates = [row["date"] for row in base["series"]]
    save_settings(root, {"liquidity_period": "kadane_discrete"})
    with (
        patch(
            "moex_spread_lab.proof.liquid_window.liquid_sub_period",
            side_effect=lambda bars, variant: _period_from(dates),
        ),
        patch("moex_spread_lab.proof.liquid_window.warmup_bars", return_value=0),
    ):
        first = _run(root)
        second = _run(root)
    assert first["run_id"] == second["run_id"]
    assert first["run_id"] != base["run_id"]


def test_search_and_evaluation_stay_inside_the_liquid_window(root: Path) -> None:
    base = _run(root)
    dates = [row["date"] for row in base["series"]]
    save_settings(root, {"liquidity_period": "kadane_discrete", "validation_percent": 30})
    lo, hi = dates[FIRST], dates[LAST]
    with (
        patch(
            "moex_spread_lab.proof.liquid_window.liquid_sub_period",
            side_effect=lambda bars, variant: _period_from(dates),
        ),
        patch("moex_spread_lab.proof.liquid_window.warmup_bars", return_value=0),
    ):
        report = research_run(ProofService(root), PAIR, optimize=True, include_plateau=False)
        periods = report["evaluation"]["periods"]
        assert lo <= periods["training"][0] and periods["training"][-1] <= hi
        if periods["validation"] is not None:
            assert lo <= periods["validation"][0] and periods["validation"][-1] <= hi
            assert periods["training"][-1] < periods["validation"][0]
        assert report["group"]["liquidity_period"] == "kadane_discrete"
        for member in report["group"]["members"]:
            assert member["liquid_window"]["first_session"] == lo
            assert member["liquid_window"]["last_session"] == hi
        final_request = {**PAIR, "parameters": report["selected_parameters"]}
        final = research_run(
            ProofService(root), final_request, optimize=False, include_plateau=False
        )
    assert all(lo <= row["date"] <= hi for row in final["series"])
    assert final["provenance"]["liquid_window"]["first_session"] == lo


def test_full_span_liquid_window_still_changes_run_identity(root: Path) -> None:
    base = _run(root)
    dates = [row["date"] for row in base["series"]]
    save_settings(root, {"liquidity_period": "kadane_discrete"})
    full_span = LiquidSubPeriod(
        variant="kadane_discrete",
        first_index=0,
        last_index=len(dates) - 1,
        first_session=dates[0],
        last_session=dates[-1],
        score=float(len(dates)),
    )
    with (
        patch(
            "moex_spread_lab.proof.liquid_window.liquid_sub_period",
            return_value=full_span,
        ),
        patch("moex_spread_lab.proof.liquid_window.warmup_bars", return_value=0),
    ):
        spanning = _run(root)
    assert [row["date"] for row in spanning["series"]] == dates
    assert spanning["run_id"] != base["run_id"]


def test_metrics_only_search_without_validation_stays_inside_the_liquid_window(
    root: Path,
) -> None:
    # validation_percent=0 takes the scalar training path (StudyWindow.proof -> metrics_only),
    # which is a different code route from the validated search above.
    base = _run(root)
    dates = [row["date"] for row in base["series"]]
    save_settings(root, {"liquidity_period": "kadane_discrete", "validation_percent": 0})
    lo, hi = dates[FIRST], dates[LAST]
    with (
        patch(
            "moex_spread_lab.proof.liquid_window.liquid_sub_period",
            side_effect=lambda bars, variant: _period_from(dates),
        ),
        patch("moex_spread_lab.proof.liquid_window.warmup_bars", return_value=0),
    ):
        report = research_run(ProofService(root), PAIR, optimize=True, include_plateau=False)
        periods = report["evaluation"]["periods"]
        assert periods["training"] == [lo, hi]
        assert periods["validation"] is None
        for member in report["group"]["members"]:
            assert member["liquid_window"]["first_session"] == lo
            assert member["liquid_window"]["last_session"] == hi
        result = report["evaluation"]["result"]
        span = date.fromisoformat(hi) - date.fromisoformat(lo)
        assert result["calendar_days"] == span.days


def test_missing_liquidity_timeframe_data_fails_closed_on_the_route(root: Path) -> None:
    # The fixture has daily candles only. Asking for hourly liquidity must not fall back to global.
    save_settings(root, {"liquidity_period": "kadane_discrete", "liquidity_timeframe": "1h"})
    with pytest.raises(LiquidityUnavailableError, match="liquidity timeframe 1h"):
        _run(root)
