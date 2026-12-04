"""Edge-case regression tests for calendar entry bands, H1 readers, and LQDT marks."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from moex_spread_lab.core.w0 import W0Error
from moex_spread_lab.strategies.calendar.h1_candles import (
    _download_h1_candles,
    _read_local_h1_fallback,
)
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

    def test_h1_readers_null_negative_volume_and_paginate_without_hardcoded_from(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "SRH6_1h.json"
            p.write_text(
                json.dumps(
                    {
                        "schema_version": "iss-candles.v1",
                        "secid": "SRH6",
                        "interval": 60,
                        "rows": [
                            {"begin": "2026-01-10 10:00:00", "open": 10, "close": 11, "volume": -5}
                        ],
                    }
                )
            )
            fb = _read_local_h1_fallback(p, "SRH6", {})
            assert fb is not None and fb[0] is not None
            self.assertIsNone(fb[0]["rows"]["2026-01-10T10:00:00"]["volume"])

            pages = [
                {
                    "candles": {
                        "columns": ["begin", "open", "close", "volume"],
                        "data": [
                            [f"2026-01-10 10:{i % 60:02d}:00", 10.0, 11.0, 5] for i in range(500)
                        ],
                    }
                },
                {
                    "candles": {
                        "columns": ["begin", "open", "close", "volume"],
                        "data": [["2026-02-01 10:00:00", 12.0, 13.0, -3]],
                    }
                },
            ]
            seen_urls: list[str] = []

            def fake_urlopen(url: str, timeout: int = 5) -> io.BytesIO:
                del timeout
                seen_urls.append(url)
                return io.BytesIO(json.dumps(pages[len(seen_urls) - 1]).encode("utf-8"))

            dl_path = Path(tmp) / "dl" / "SRM6_1h.json"
            with patch("urllib.request.urlopen", side_effect=fake_urlopen):
                src, err = _download_h1_candles(dl_path, "SRM6")
            self.assertIsNone(err)
            assert src is not None
            self.assertEqual(len(seen_urls), 2)
            self.assertNotIn("from=2026-06-01", seen_urls[0])
            self.assertIn("start=500", seen_urls[1])
            self.assertIsNone(src["rows"]["2026-02-01T10:00:00"]["volume"])

    def test_benchmark_price_at_rejects_empty_and_pre_history_dates(self) -> None:
        with self.assertRaises(W0Error):
            _benchmark_price_at({}, [], "2026-03-03")
        with self.assertRaises(W0Error):
            _benchmark_price_at({"2026-03-02": 100.0}, ["2026-03-02"], "2026-01-15")


if __name__ == "__main__":
    unittest.main()


def test_marked_ledger_rejects_duplicate_entry_dates() -> None:
    import pytest

    from moex_spread_lab.strategies.calendar.proof_ledger import simulate_marked_ledger

    trades = [
        {"number": n, "entry": {"date": "2026-06-01"}, "exit": {"date": "2026-06-03"}}
        for n in (1, 2)
    ]
    with pytest.raises(W0Error, match="Два входа сигнала на одну дату"):
        simulate_marked_ledger([], trades, 1, compact=True)
