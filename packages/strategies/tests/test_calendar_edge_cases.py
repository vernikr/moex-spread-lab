"""Edge-case regression tests for calendar entry bands, H1 readers, and LQDT marks."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

from moex_spread_lab.core.w0 import W0Error
from moex_spread_lab.strategies.calendar.h1_candles import _parse_candle_rows, read_h1_candles
from moex_spread_lab.strategies.calendar_eval import _benchmark_price_at
from moex_spread_lab.strategies.calendar_zscore.engine import compute_calendar_zscore_entry_bands


class CalendarEdgeCasesTests(unittest.TestCase):
    def test_zscore_entry_bands_require_contiguous_signal_eligible_bars(self) -> None:
        series = [
            {
                "date": f"2026-06-{i + 1:02d}",
                "spread": 100.0 + (i % 3) * 5.0,
                "far": 30000.0,
                "point_value_rub": 1.0,
                "volume_eligible": True,
                "signal_eligible": i != 3,
                "entry_eligible": True,
            }
            for i in range(8)
        ]
        bands = compute_calendar_zscore_entry_bands(
            series, {"window": 3, "entry_z": 1.5}, "next_open"
        )
        for idx in (3, 4, 5, 6):
            self.assertIsNone(bands[idx].buy_level)
        self.assertIsNotNone(bands[7].buy_level)

    def test_h1_parser_zeroes_negative_volume(self) -> None:
        rows = _parse_candle_rows(
            [{"begin": "2026-01-10 10:00:00", "open": 10, "close": 11, "volume": -5}]
        )
        self.assertEqual(rows["2026-01-10T10:00:00"]["volume"], 0.0)

    def test_missing_h1_series_is_reported_without_network_or_writes(self) -> None:
        """#462: runtime readers never fetch or write data/w1/candles/1h."""

        class NoSource:
            def resolve_h1(self, _secid: str) -> tuple[None, dict[str, str]]:
                return None, {"code": "no_local_file"}

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch("urllib.request.urlopen", side_effect=AssertionError("network")):
                for allow_fetch, reason in ((True, "no_local_h1_file"), (False, "no_local_file")):
                    result = read_h1_candles(
                        root, cast(Any, NoSource()), "SRM6", {}, allow_fetch=allow_fetch
                    )
                    self.assertEqual(result, (None, reason))
            self.assertEqual(list(root.rglob("*")), [])

    def test_benchmark_price_at_rejects_empty_and_pre_history_dates(self) -> None:
        with self.assertRaises(W0Error):
            _benchmark_price_at({}, [], "2026-03-03")
        with self.assertRaises(W0Error):
            _benchmark_price_at({"2026-03-02": 100.0}, ["2026-03-02"], "2026-01-15")


if __name__ == "__main__":
    unittest.main()


def test_marked_ledger_accepts_concurrent_entry_dates() -> None:
    """Two trades entering on the same date now coexist (volume-capped entry, #508).

    The marked ledger groups all same-bar intents and replays them as an open
    portfolio; it must no longer reject the second same-date entry.
    """
    from moex_spread_lab.strategies.calendar.proof_ledger import simulate_marked_ledger

    trades = [
        {
            "number": n,
            "side": "long_spread",
            "entry": {"date": "2026-06-01", "spread_fill": 0.0, "costs": {}},
            "exit": {"date": "2026-06-03", "spread_fill": 0.0, "costs": {}},
            "reason": "signal",
        }
        for n in (1, 2)
    ]
    rows = [{"date": "2026-06-01", "mult": 1.0, "spread_price": 0.0, "volume_eligible": True}]
    # No exception: both same-date trades are accepted into the portfolio.
    ledger, _marked, _cum = simulate_marked_ledger(rows, trades, compact=True)
    assert ledger  # the ledger ran and produced rows
