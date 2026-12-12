"""Shared boilerplate for ordinary pair and funding-carry strategy plugins."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal

from moex_spread_lab.core.contracts import (
    CompatibilityVerdict,
    InstrumentContext,
    ParameterSpec,
    StrategyIntentRun,
    WindowSnapshot,
)
from moex_spread_lab.core.settings import ResearchSettings
from moex_spread_lab.core.w0 import W0Error

from .parameter_validation import validate_parameter_map


class PairPluginBase:
    """Shared boilerplate for ordinary pair/carry ``StrategyPlugin`` implementations."""

    strategy_id: str
    supported_universes: frozenset[str]
    supported_fills: tuple[str, ...]
    trust_tier: Literal["builtin", "plugin"] = "builtin"
    _schema: tuple[ParameterSpec, ...] = ()

    def _intent_run(
        self, fill: str, parameters: dict[str, Any], intents: tuple[dict[str, Any], ...]
    ) -> StrategyIntentRun:
        return StrategyIntentRun(
            strategy_id=self.strategy_id, fill=fill, parameters=parameters, intents=intents
        )

    def parameter_schema(
        self, context: InstrumentContext | None = None
    ) -> tuple[ParameterSpec, ...]:
        return self._schema

    def validate_parameters(
        self, raw: Mapping[str, Any], context: InstrumentContext | None = None
    ) -> dict[str, Any]:
        return validate_parameter_map(raw, self.parameter_schema(context))

    def check_compatibility(
        self, window: WindowSnapshot, settings: ResearchSettings | None = None
    ) -> CompatibilityVerdict:
        if window.universe not in self.supported_universes:
            return CompatibilityVerdict(False, "Выбранная стратегия неприменима к этому типу пары.")
        return CompatibilityVerdict(True)

    def prepare_intent_eval(
        self, window: WindowSnapshot, params: Mapping[str, Any], fill: str, incompatible_reason: str
    ) -> dict[str, Any]:
        if fill not in self.supported_fills:
            raise W0Error("Выбранный режим исполнения не поддерживается этой стратегией.")
        ctx = InstrumentContext(
            universe=window.universe, pair=window.pair, timeframe=window.timeframe
        )
        validated = self.validate_parameters(params, ctx)
        verdict = self.check_compatibility(window)
        if not verdict.compatible:
            raise W0Error(verdict.reason or incompatible_reason)
        return validated


__all__ = ["PairPluginBase"]
