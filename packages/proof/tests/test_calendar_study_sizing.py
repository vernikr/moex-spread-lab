"""calendar-study (CLI) sizes every window like the GUI replay (refs #660)."""

from __future__ import annotations

from pathlib import Path

from moex_spread_lab.core.settings import ResearchSettings, read_settings
from moex_spread_lab.proof.proof_search import research_run
from moex_spread_lab.proof.service import ProofService
from moex_spread_lab.strategies.calendar.calendar_spreads import CalendarData
from moex_spread_lab.strategies.calendar.study import _evaluate_asset_study
from moex_spread_lab.strategies.calendar_eval import read_benchmark
from workspace_fixtures import build_calendar_root


def _variant(study: dict, strategy: str, fill: str) -> dict:
    return next(v for v in study["variants"] if v["strategy"] == strategy and v["variant"] == fill)


def test_study_variant_totals_match_the_gui_sized_replay(tmp_path: Path) -> None:
    build_calendar_root(tmp_path)
    cal = CalendarData(tmp_path)
    settings = ResearchSettings(**read_settings(tmp_path))
    benchmark = read_benchmark(tmp_path / "data/benchmark/lqdt-lineage.json")
    window = cal.window("SR", "SRH3/SRM3")

    study = _evaluate_asset_study("SR", [window], cal, settings, benchmark)

    gui = research_run(
        ProofService(tmp_path),
        {
            "asset": "SR",
            "pair": "SRH3/SRM3",
            "strategy": "zscore_mean_reversion",
            "fill": "next_open",
            "parameters": {},
            "universe": "calendar_native",
        },
        optimize=False,
    )
    row = _variant(study, "zscore_mean_reversion", "next_open")
    summary = gui["summary"]
    assert row["trades"] == summary["trades"] == 4
    assert row["gross_rub"] == summary["gross_rub"]
    assert row["costs_rub"] == summary["costs_rub"]
    assert row["net_rub"] == summary["net_rub"]
    assert row["excess_over_lqdt_on_margin_rub"] == round(summary["excess_over_lqdt_rub"], 2)
    assert row["lqdt_on_pair_margin_while_open_rub"] == round(summary["lqdt_on_margin_rub"], 2)
    # Sized, not one spread per trade: the GUI sizes these trades above one contract.
    assert summary["max_quantity"] > 1
