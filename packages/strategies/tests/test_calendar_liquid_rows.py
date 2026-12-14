"""Calendar liquid sub-period: [L, R] accounting rows and warm-up signal rows (issue #669)."""

from __future__ import annotations

import pytest

from moex_spread_lab.core.liquidity import LiquidityUnavailableError
from moex_spread_lab.strategies.calendar.proof_runner import liquid_key, liquid_rows


def _rows(volumes: list[float]) -> list[dict[str, object]]:
    return [
        {
            "date": f"2026-01-{index + 1:02d}",
            "spread_volume": volume,
            "margin": 20_000.0,
        }
        for index, volume in enumerate(volumes)
    ]


def _liquidity(variant: str = "kadane_discrete", warmup: int = 2) -> dict[str, object]:
    return {
        "variant": variant,
        "entry_volume_cap_percent": 5.0,
        "initial_capital": 300_000.0,
        "warmup_bars": warmup,
        "timeframe": "global",
    }


def test_full_history_returns_rows_unchanged() -> None:
    rows = _rows([0.0, 1000.0, 0.0])
    signal, account, summary = liquid_rows({"has_native_spread_volume": True}, rows, None)
    assert signal is rows and account is rows and summary is None
    assert liquid_key({"variant": "full"}) is None


def test_account_is_exactly_the_liquid_period_and_signals_add_warmup() -> None:
    # 15 contracts per trade at this margin: 1000 contracts is far above the 20 * 15 threshold.
    rows = _rows([0.0, 0.0, 0.0, 1000.0, 1000.0, 1000.0, 1000.0, 0.0, 0.0, 0.0])
    signal, account, summary = liquid_rows(
        {"has_native_spread_volume": True}, rows, _liquidity(warmup=2)
    )
    assert summary is not None
    assert summary["first_session"] == "2026-01-04" and summary["last_session"] == "2026-01-07"
    assert [r["date"] for r in account] == [
        "2026-01-04",
        "2026-01-05",
        "2026-01-06",
        "2026-01-07",
    ]
    # Warm-up: two bars before L feed signals only; they never enter the account rows.
    assert signal[0]["date"] == "2026-01-02"
    assert signal[-1]["date"] == "2026-01-07"
    assert summary["warmup_start_index"] == 1 and summary["first_index"] == 3


def test_window_without_native_spread_volume_is_unavailable_not_full_history() -> None:
    rows = _rows([1000.0, 1000.0, 1000.0])
    with pytest.raises(LiquidityUnavailableError, match="native spread volume"):
        liquid_rows({"has_native_spread_volume": False}, rows, _liquidity())
    with pytest.raises(LiquidityUnavailableError, match="native spread volume"):
        liquid_rows(
            {"has_native_spread_volume": True},
            [{"date": "2026-01-01", "spread_volume": None, "margin": 20_000.0}],
            _liquidity(),
        )


def test_no_positive_liquid_run_is_unavailable() -> None:
    rows = _rows([0.0, 0.0, 0.0])
    with pytest.raises(LiquidityUnavailableError):
        liquid_rows({"has_native_spread_volume": True}, rows, _liquidity())


def test_liquid_key_separates_liquid_runs_from_full_history_cache_entries() -> None:
    assert liquid_key(None) is None
    key = liquid_key(_liquidity(variant="kadane_log", warmup=5))
    assert key is not None and key != liquid_key(_liquidity(variant="kadane_discrete", warmup=5))
