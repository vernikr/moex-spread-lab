"""Declarative ``StrategyPlugin`` for ordinary futures-pair Z-score mean reversion."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal

from moex_spread_lab.accounting.costs import tariff_profile
from moex_spread_lab.core.constants import DEFAULT_FAR_POINT_VALUE_RUB
from moex_spread_lab.core.contracts import (
    CompatibilityVerdict,
    EntryBandPoint,
    ParameterSpec,
    StrategyIntentRun,
    WindowSnapshot,
)
from moex_spread_lab.core.settings import ResearchSettings
from moex_spread_lab.core.universe import PAIR_UNIVERSE
from moex_spread_lab.core.w0 import W0Error

from ..base import PRICE_FILLS, PairPluginBase
from .engine import compute_pair_entry_bands, run_mean_reversion_baseline
from .fast_scan import compute_rolling_z, row_quote_ok

LIQUID_START_KEY = "liquid_start_index"


def liquid_start_index(window: WindowSnapshot) -> int:
    """Index in ``window.rows`` where the liquid sub-period ``[L, ...]`` begins.

    Absent means the whole window is trading history (index 0), so existing callers
    are unaffected. Anything else must point at an existing row.
    """
    value = window.extra.get(LIQUID_START_KEY, 0)
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value < len(window.rows):
        raise W0Error("Некорректное начало ликвидного периода для стратегии.")
    return value


class PairMeanReversionPlugin(PairPluginBase):
    strategy_id: str = "mean_reversion"
    family_id: str = "mean_reversion"
    label_ru: str = "Возврат спреда к среднему"
    short_label_ru: str = "возврат к среднему"
    supported_universes: frozenset[str] = frozenset({PAIR_UNIVERSE})
    supported_fills: tuple[str, ...] = ("next_open", "next_close", "reference_same_bar")
    requires_daily_bars: bool = False

    # Declarative adapter metadata (consumed via moex_spread_lab.core.contracts helpers).
    proof_adapter: Literal["pair_price_intents.v1"] = "pair_price_intents.v1"
    family_parameter_aliases: Mapping[str, str] = {"window": "lookback"}
    ui_field_order: tuple[str, ...] = ("entry_z", "exit_z", "lookback")
    _schema = (
        ParameterSpec("lookback", "Окно · набл.", "int", 20, 5, 80, 1),
        ParameterSpec("entry_z", "Вход · z", "float", 2.0, 0.5, 5.0, 0.1),
        ParameterSpec("exit_z", "Выход · z", "float", 0.5, 0.0, 4.0, 0.1),
    )

    def check_compatibility(
        self, window: WindowSnapshot, settings: ResearchSettings | None = None
    ) -> CompatibilityVerdict:
        verdict = super().check_compatibility(window, settings)
        if not verdict.compatible:
            return verdict
        priced = [row for row in window.rows if row_quote_ok(row, False)]
        if len(priced) < 2:
            return CompatibilityVerdict(False, "fewer than two common priced observations")
        return CompatibilityVerdict(True)

    def evaluate_intents(
        self, window: WindowSnapshot, params: Mapping[str, Any], fill: str
    ) -> StrategyIntentRun:
        validated = self.prepare_intent_eval(window, params, fill, "incompatible window")
        full_rows = list(window.rows)
        delay, fill_quote = PRICE_FILLS[fill]
        cost_profile = (
            dict(window.cost_profile)
            if window.cost_profile is not None
            else tariff_profile(float(window.slippage_ticks))
        )
        lookback = int(validated["lookback"])
        # Rows before the liquid start are warmup: they feed the z-score only. The
        # engine runs from the liquid start, so the account, ledger and benchmark begin there.
        start = liquid_start_index(window)
        pre_z = compute_rolling_z([float(r["spread_ticks"]) for r in full_rows], lookback, delay)
        series = {
            "near": window.near,
            "far": window.far,
            "timeframe": window.timeframe,
            "contracts": dict(window.contracts),
            "rows": full_rows[start:],
            "provenance": dict(window.extra.get("provenance", {})),
        }
        report = run_mean_reversion_baseline(
            series,
            initial_capital=window.initial_capital_rub,
            lookback=lookback,
            entry_z=float(validated["entry_z"]),
            exit_z=float(validated["exit_z"]),
            quantity=1,
            decision_delay_bars=delay,
            analysis_role="diagnostic_only",
            cost_profile=cost_profile,
            fill=fill_quote,
            cash_in_lqdt=True,
            funding_swaprates=dict(window.funding_swaprates) if window.funding_swaprates else None,
            sizing_intents=True,
            metrics_only=True,
            precomputed_z=pre_z[start:],
            # Warmup is already inside pre_z; decisions run from the liquid start.
            decision_start=0 if start else None,
        )
        signal_days_by_entry: dict[str, str] = {}
        for index, row in enumerate(full_rows):
            entry = str(row.get("timestamp", row["date"]))
            key = entry[:10] if window.timeframe == "1d" else entry[:19].replace(" ", "T")
            signal_row = full_rows[max(0, index - delay)]
            sig_stamp = str(signal_row.get("timestamp", signal_row["date"]))
            signal_days_by_entry[key] = (
                str(signal_row["date"])[:10] if window.timeframe == "1d" else sig_stamp
            )

        def signal_day(entry: str) -> str:
            key = entry[:10] if window.timeframe == "1d" else entry[:19].replace(" ", "T")
            return signal_days_by_entry[key]

        intents = tuple(
            {
                "side": "long_spread"
                if row["direction"] == "long_near_short_far"
                else "short_spread",
                "entry_date": row["entry_date"],
                "exit_date": row["exit_date"],
                "entry_near_fill": row["entry_near_fill"],
                "entry_far_fill": row["entry_far_fill"],
                "exit_near_fill": row["exit_near_fill"],
                "exit_far_fill": row["exit_far_fill"],
                "entry_signal_z": row["entry_signal_z"],
                "signal": {
                    "kind": "z",
                    "date": signal_day(row["entry_date"]),
                    "value": row["entry_signal_z"],
                },
                "reason": row["exit_reason"],
            }
            for row in report["trades"]
        )
        return self._intent_run(fill, validated, intents)

    def compute_entry_bands(
        self,
        series: list[dict[str, Any]],
        params: Mapping[str, Any],
        fill: str,
        *,
        far_point_value_rub: float = DEFAULT_FAR_POINT_VALUE_RUB,
    ) -> list[EntryBandPoint]:
        if fill not in PRICE_FILLS:
            raise W0Error("Выбранный режим исполнения не поддерживается этой стратегией.")
        relevant = {k: params[k] for k in ("lookback", "entry_z", "exit_z") if k in params}
        validated = self.validate_parameters(relevant)
        return compute_pair_entry_bands(
            series, validated, fill, far_point_value_rub=far_point_value_rub
        )


PLUGIN = PairMeanReversionPlugin()
