"""Confirmed MOEX weekend sessions keep their LQDT marks on every pair family."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from moex_spread_lab.data.universe import PAIRS
from moex_spread_lab.strategies.funding_carry.proof_funding import NO_CLEARING
from moex_spread_lab.strategies.pair_screener import inputs as inputs_module
from moex_spread_lab.strategies.pair_screener.catalog import _pair_bar_stats
from moex_spread_lab.strategies.pair_screener.inputs import ScreenerInputs
from strategy_fixtures import write_lqdt_lineage, write_near_far_contracts


@pytest.mark.parametrize("pair_id", ["GLZ6/GLH7", "MXZ6/MMZ6"])
def test_non_perpetual_pairs_keep_confirmed_weekend_session_candles(
    tmp_path: Path, pair_id: str
) -> None:
    pair = next(p for p in PAIRS if p["pair_id"] == pair_id)
    assert pair["family"] != "perpetual_quarterly_same_asset"
    inputs = ScreenerInputs(tmp_path)
    inputs.contracts.parent.mkdir(parents=True, exist_ok=True)
    inputs.benchmark.parent.mkdir(parents=True, exist_ok=True)
    write_near_far_contracts(
        inputs.contracts,
        near={"secid": pair["near"], "expiry": "2026-12-17"},
        far={"secid": pair["far"], "expiry": "2027-03-18"},
    )
    weekdays = ["2025-08-13", "2025-08-14", "2025-08-15", "2025-08-18", "2025-08-19"]
    write_lqdt_lineage(inputs.benchmark, {day: 1 + i * 0.0003 for i, day in enumerate(weekdays)})
    sessions = sorted({*weekdays, *NO_CLEARING})
    for secid, offset in ((pair["near"], 0.0), (pair["far"], 1.0)):
        path = inputs.candles(pair_id, secid)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(
                {
                    "schema_version": "iss-candles.v1",
                    "secid": secid,
                    "interval": 24,
                    "rows": [
                        {
                            "begin": f"{day} 00:00:00",
                            "open": 100 + offset + i,
                            "close": 100 + offset + i,
                            "volume": 500,
                        }
                        for i, day in enumerate(sessions)
                    ],
                }
            ),
            encoding="utf-8",
        )
    series, book = inputs_module.pair_price_inputs(inputs, pair, funding=None, timeframe="1d")
    assert book is None
    marks = {
        row["date"]: (row["benchmark_mark_kind"], row["benchmark_mark_date"])
        for row in series["rows"]
    }
    assert [row["date"] for row in series["rows"]] == sessions
    for day in NO_CLEARING:
        assert marks[day] == ("prior_daily_close", "2025-08-15")
    assert marks["2025-08-18"] == ("daily_close_same_date", "2025-08-18")
    _, _, observations = _pair_bar_stats(inputs, pair_id, pair["near"], pair["far"], "1d")
    assert observations == len(series["rows"])
