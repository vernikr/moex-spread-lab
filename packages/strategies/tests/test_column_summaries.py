"""Typed-column summaries must equal the row-based reference implementations."""

from __future__ import annotations

import random

from moex_spread_lab.strategies.pair_data import daily_volumes, daily_volumes_from_columns
from moex_spread_lab.strategies.pair_screener.inputs import (
    BarSeries,
    CandleSummary,
    _leg_summary_through,
    candle_summary_from_columns,
)

BEGINS = [
    "2026-01-01 10:00:00",
    "2026-01-01 11:00:00",
    "2026-01-02 10:00:00",
    "2026-01-03 10:00:00",
    "2026-01-04 10:00:00",
    "2026-01-05 10:00:00",
    "2026-01-06 10:00:00",
]


def _random_rows(seed: int) -> tuple[list[str | None], list[object], list[int | None], list[dict]]:
    rng = random.Random(seed)
    begins: list[str | None] = []
    closes: list[object] = []
    volumes: list[int | None] = []
    rows: list[dict] = []
    for _ in range(200):
        begin = rng.choice([*BEGINS, None, "short"])
        close = rng.choice([1.5, 2.0, None, 3])
        volume = rng.choice([0, 1, 5, None, -1])
        begins.append(begin)
        closes.append(close)
        volumes.append(volume)
        rows.append({"begin": begin, "close": close, "volume": volume, "open": 1.0})
    return begins, closes, volumes, rows


def _series(rows: list[dict], key: tuple) -> BarSeries:
    return BarSeries(
        schema_version="iss-candles.v1",
        secid="NEAR",
        interval=24,
        timeframe="1d",
        rows=tuple(rows),
        source_path="x",
        source_sha256="0" * 64,
        backend="test",
        cache_key=key,
        metadata={},
    )


def test_daily_volumes_column_twin_matches_row_rule() -> None:
    for seed in range(5):
        begins, _closes, volumes, rows = _random_rows(seed)
        assert daily_volumes_from_columns(begins, volumes) == daily_volumes(rows)


def test_column_summary_matches_row_summary() -> None:
    for seed in range(5):
        begins, closes, volumes, rows = _random_rows(seed)
        expected = _leg_summary_through(_series(rows, ("test", seed)), None)
        got = candle_summary_from_columns(begins, closes, volumes)
        assert got == expected
        for through in ("2026-01-03", "2026-01-02 10:30:00", "2026-01-06"):
            expected = _leg_summary_through(_series(rows, ("test", seed, through)), through)
            got = candle_summary_from_columns(begins, closes, volumes, through=through)
            assert got == expected, through


def test_summary_shapes_are_stable() -> None:
    summary: CandleSummary = candle_summary_from_columns(["2026-01-01 10:00:00"], [1.0], [2])
    assert summary["timestamps"] == frozenset({"2026-01-01 10:00:00"})
    assert summary["closes"] == {"2026-01-01T10:00:00": 1.0}
    assert summary["volumes"] == {"2026-01-01": 2.0}
