"""The chart z-score has the same warmup as the plugin: bars before L feed the rolling window."""

from array import array
from types import SimpleNamespace

from moex_spread_lab.proof.market_window import chart_signal_z
from moex_spread_lab.strategies.pair_mean_reversion.engine import compute_rolling_z


def test_chart_z_from_the_liquid_start_uses_the_pre_L_history() -> None:
    ticks = [float((i * 7) % 11) for i in range(40)]
    rows = [{"date": f"d{i:02d}"} for i in range(40)]
    liquid_start = 25
    window = SimpleNamespace(
        spec=SimpleNamespace(cache=None, through=None),
        warmup_spread_ticks=array("d", ticks),
        analysis_rows=rows[liquid_start:],
    )

    z = chart_signal_z(window, 5, 1)

    full = compute_rolling_z(ticks, lookback=5, decision_delay_bars=1)
    expected = {
        rows[i]["date"]: round(float(full[i]), 8) if i - 1 >= 5 and full[i] is not None else None
        for i in range(liquid_start, 40)
    }
    assert z == expected
    # The first bar at L already has a value: the window is not restarted at L.
    assert z["d25"] is not None
