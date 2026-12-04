"""Persistent signals emit independent overlapping intents through every built-in path."""

from __future__ import annotations

from dataclasses import replace
from itertools import pairwise
from pathlib import Path
from typing import cast
from unittest.mock import patch

from conformance_fixtures import (
    FUNDING_PARAMS,
    PAIR_PARAMS,
    RUONIA_PARAMS,
    ZSCORE_PARAMS,
    calendar_fixture,
    funding_carry_fixture,
    pair_mean_reversion_fixture,
)
from moex_spread_lab.accounting.position_sizing import size_proof
from moex_spread_lab.core.contracts import StrategyPlugin
from moex_spread_lab.core.settings import ResearchSettings
from moex_spread_lab.strategies.calendar.intents import calendar_intent_trades
from moex_spread_lab.strategies.calendar_ruonia.plugin import PLUGIN as RUONIA_PLUGIN
from moex_spread_lab.strategies.calendar_zscore.plugin import PLUGIN as ZSCORE_PLUGIN
from moex_spread_lab.strategies.funding_carry.intents import carry_settlement_intents
from moex_spread_lab.strategies.funding_carry.plugin import PLUGIN as CARRY_PLUGIN
from moex_spread_lab.strategies.pair_mean_reversion.plugin import PLUGIN as PAIR_PLUGIN


def _has_shared_exit(intents) -> bool:
    exits = [intent["exit_date"] for intent in intents]
    return len(set(exits)) < len(exits)


def test_pair_persistent_long_and_short_signals_match_c99_and_python() -> None:
    window, _ = pair_mean_reversion_fixture()
    native = PAIR_PLUGIN.evaluate_intents(window, PAIR_PARAMS, "next_open").intents
    with patch(
        "moex_spread_lab.strategies.pair_mean_reversion.fast_scan.load_fastcore",
        return_value=None,
    ):
        fallback = PAIR_PLUGIN.evaluate_intents(window, PAIR_PARAMS, "next_open").intents
    assert native == fallback
    assert _has_shared_exit(native)
    assert {intent["side"] for intent in native} == {"long_spread", "short_spread"}
    assert len({intent["entry_date"] for intent in native}) == len(native)


def test_calendar_persistent_signals_match_c99_and_python() -> None:
    window, _ = calendar_fixture()
    cases = (
        (
            ZSCORE_PLUGIN,
            ZSCORE_PARAMS,
            "moex_spread_lab.strategies.calendar_zscore.engine.load_fastcore",
        ),
        (
            RUONIA_PLUGIN,
            RUONIA_PARAMS,
            "moex_spread_lab.strategies.calendar_ruonia.engine.load_fastcore",
        ),
    )
    for plugin, params, loader_path in cases:
        native = plugin.evaluate_intents(window, params, "next_open").intents
        with patch(loader_path, return_value=None):
            fallback = plugin.evaluate_intents(window, params, "next_open").intents
        assert native == fallback
        assert _has_shared_exit(native)
        assert len({intent["entry_date"] for intent in native}) == len(native)


def test_funding_carry_repeats_each_active_settlement_and_validator_allows_overlap(
    tmp_path: Path,
) -> None:
    window, _ = funding_carry_fixture(tmp_path)
    raw = CARRY_PLUGIN.evaluate_intents(window, FUNDING_PARAMS, "same_day_settlement").intents
    validated = carry_settlement_intents(CARRY_PLUGIN, window, FUNDING_PARAMS)
    assert len(raw) == len(validated) > 2
    assert _has_shared_exit(raw)
    assert len({trade["entry_date"] for trade in validated}) == len(validated)


def _calendar_sizing_unit(rows: list[dict], intents: list[dict]) -> tuple[dict, dict[str, float]]:
    series = [
        {
            "date": row["date"],
            "near": row["near_close"],
            "far": row["far_close"],
            "near_open": row["near_close"],
            "far_open": row["far_close"],
            "spread": row["spread"],
            "point_value_rub": 1.0,
            "volume_eligible": True,
            "entry_eligible": True,
            "exit_eligible": True,
            "spread_volume": row.get("min_volume"),
            "near_volume": row.get("near_volume"),
            "far_volume": row.get("far_volume"),
            "funding_rub": None,
            "funding_contracts": 0,
        }
        for row in rows
    ]
    trades = [
        {
            "side": "long_spread" if intent["direction"] > 0 else "short_spread",
            "signal": intent["signal"],
            "entry": {
                "date": intent["entry"]["date"],
                "near_price": intent["entry"]["near_close"],
                "far_price": intent["entry"]["far_close"],
                "spread_fill": intent["entry_price"],
            },
            "exit": {
                "date": intent["exit"]["date"],
                "near_price": intent["exit"]["near_close"],
                "far_price": intent["exit"]["far_close"],
                "spread_fill": intent["exit_price"],
            },
            "open_at_end": intent["reason"] == "end_of_window",
        }
        for intent in intents
    ]
    unit = {
        "run_id": "persistent-calendar-signal",
        "universe": "calendar_native",
        "selection": {
            "universe": "calendar_native",
            "strategy": "zscore_mean_reversion",
            "parameters": ZSCORE_PARAMS,
            "fill": "next_open",
        },
        "instrument": {"near": "SRH6", "far": "SRM6"},
        "contract": {"tick_size": 1.0, "point_value_rub": 1.0, "tariff_group": "stock"},
        "window": {},
        "series": series,
        "trades": trades,
        "summary": {},
        "notes": [],
    }
    return unit, dict.fromkeys((row["date"] for row in rows), 1.0)


def test_zero_volume_entry_is_skipped_and_persistent_signal_retries_next_bar() -> None:
    window, _ = calendar_fixture()
    rows = [dict(row) for row in window.rows]
    for row in rows:
        row.update(min_volume=20.0, near_volume=20.0, far_volume=20.0)
    initial = calendar_intent_trades(
        cast(StrategyPlugin, ZSCORE_PLUGIN),
        replace(window, rows=tuple(rows)),
        ZSCORE_PARAMS,
        "next_open",
    )
    first, second = next(
        (left, right)
        for left, right in pairwise(initial)
        if left["exit"]["date"] == right["exit"]["date"]
    )
    first_day, second_day = first["entry"]["date"], second["entry"]["date"]
    for row in rows:
        if row["date"] == first_day:
            row.update(min_volume=0.0, near_volume=0.0, far_volume=0.0)
    snapshot = replace(window, rows=tuple(rows))
    intents = calendar_intent_trades(
        cast(StrategyPlugin, ZSCORE_PLUGIN), snapshot, ZSCORE_PARAMS, "next_open"
    )
    unit, marks = _calendar_sizing_unit(rows, intents)
    settings = ResearchSettings(entry_volume_cap_percent=5.0, price_fill="next_open")
    proof = size_proof(unit, marks, settings, {})
    accepted_days = {trade["entry"]["date"] for trade in proof["trades"]}
    assert first_day not in accepted_days
    assert second_day in accepted_days
    assert any(skip["date"] == first_day for skip in proof["skipped_entries"])
