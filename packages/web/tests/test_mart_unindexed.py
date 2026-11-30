"""A validated generation must never use unindexed candle or summary files."""

import json
import sys
from pathlib import Path

import pytest

from moex_spread_lab.data.lake.market_store import MarketDataStore
from moex_spread_lab.data.lake.refresh_publication import publish_mart
from moex_spread_lab.strategies.calendar.data_cache import resolve_intraday_till
from moex_spread_lab.strategies.calendar.h1_candles import read_h1_candles

_REPO = Path(__file__).resolve().parents[3]


def test_mart_ignores_unindexed_hourly_candles_and_summary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for path in (_REPO / "packages/proof/tests", _REPO / "tests"):
        if str(path) not in sys.path:
            monkeypatch.syspath_prepend(str(path))
    from test_mart_proof_parity import _prepare_mart_eligible_workspace

    _prepare_mart_eligible_workspace(tmp_path)
    publish_mart(tmp_path)
    extra = tmp_path / "data/w1/candles/1h/EXTRA_1h.json"
    extra.parent.mkdir(parents=True, exist_ok=True)
    extra.write_text(json.dumps({"rows": [{"begin": "2026-01-01", "close": 7}]}))
    (tmp_path / "data/w1/candles/summary.json").write_text(
        json.dumps({"interval": 60, "till": "2099-12-31"})
    )
    data, reason = read_h1_candles(
        tmp_path, MarketDataStore(tmp_path), "EXTRA", {}, set(), allow_fetch=True, offline=True
    )
    assert data is None and reason == "no_local_h1_file"
    assert resolve_intraday_till(tmp_path, [{"last_date": "2026-01-02 15:00:00"}]) == "2026-01-02"
