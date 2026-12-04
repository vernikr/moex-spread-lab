"""Pair-plugin proof route.

A registered daily-pair plugin supplies trusted entry/exit intents; prices, costs,
ledger and capital accounting are calculated here, independently of the plugin.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, cast

from moex_spread_lab.accounting.position_sizing import size_proof
from moex_spread_lab.core.contracts import WindowSnapshot
from moex_spread_lab.core.settings import ResearchSettings
from moex_spread_lab.core.universe import PAIR_UNIVERSE
from moex_spread_lab.core.w0 import W0Error
from moex_spread_lab.strategies import pair_fill
from moex_spread_lab.strategies.funding_carry.proof_funding import ProofFunding
from moex_spread_lab.strategies.pair_screener import _pair
from moex_spread_lab.strategies.registry import builtin_pair_strategies

from .pair_plugin_accounting import prepare_daily_pair_unit as _prepare_daily_pair_unit
from .payload_tools import (
    benchmark_marks,
)
from .sized_payload import enrich_sized_payload


class PairPluginRoute:
    """Pair-plugin route: plugin intents with an independently calculated account."""

    def __init__(
        self, service: Any, selection: dict[str, Any], settings: ResearchSettings, plugin: Any
    ):
        self.service = service
        self.selection = selection
        self.settings = settings
        self.plugin = plugin
        self._builtin = plugin.strategy_id in builtin_pair_strategies()

    def _template_request(self, req: dict[str, Any], fill: str) -> dict[str, Any]:
        """Native template request; a built-in proves its own engine with real parameters."""
        if self._builtin:
            return {**req, "parameters": dict(req.get("parameters") or {}), "fill": fill}
        return {**req, "strategy": "mean_reversion", "parameters": {}, "fill": fill}

    def _ensure_request(self, request: Any, pair_id: str) -> None:
        """Reject a request that does not match the prepared plugin window."""
        req = cast(dict[str, Any], request)
        if (
            not isinstance(request, dict)
            or req.get("strategy") != self.plugin.strategy_id
            or req.get("universe") != PAIR_UNIVERSE
            or req.get("pair") != pair_id
            or req.get("quantity") not in (None, 1)
        ):
            raise W0Error("Запрос не соответствует подготовленному окну плагина.")

    def _validate_window(self) -> dict[str, str]:
        """Reject windows the plugin cannot serve and resolve the pair being proven."""
        if (
            self.selection.get("universe") != PAIR_UNIVERSE
            or self.settings.timeframe not in ("1d", "1h")
            or (self.settings.timeframe == "1h" and self.plugin.requires_daily_bars)
        ):
            raise W0Error("Парный плагин не поддерживает выбранное окно или интервал.")
        return _pair(self.selection.get("pair"))

    def _prepared_inputs(self, pair: dict[str, str]) -> tuple[Any, ...]:
        """Series, funding window and provenance shared by every trial of this window."""
        inputs = self.service.screener_inputs
        series, _, funding_window, provenance = self.service._price_inputs(
            inputs,
            pair,
            ProofFunding(inputs),
            self.settings.validation_percent,
            self.settings.timeframe,
        )
        snapshot = WindowSnapshot(
            universe=PAIR_UNIVERSE,
            pair=pair["pair_id"],
            timeframe=self.settings.timeframe,
            near=pair["near"],
            far=pair["far"],
            rows=series["rows"],
            contracts=series["contracts"],
        )
        marks = {row["date"]: row["benchmark_price"] for row in series["rows"]}
        return (
            snapshot,
            funding_window,
            marks,
            series,
            provenance,
            benchmark_marks(inputs.benchmark),
        )

    def prepare(self) -> Callable[..., dict[str, Any]]:
        """Return the request-scoped replay callable for this plugin window."""
        pair = self._validate_window()
        # Native pair preparation validates required market and funding inputs. A built-in
        # keeps its real parameters: the native replay is the canonical intent pipeline itself.
        native_selection: dict[str, Any] = {
            **self.selection,
            "strategy": "mean_reversion",
            "parameters": (dict(self.selection.get("parameters") or {}) if self._builtin else {}),
        }
        native = self.service._prepare_native(native_selection, settings=self.settings)
        prepared = None if self._builtin else self._prepared_inputs(pair)

        def replay(
            request: Any,
            through: str | None = None,
            *,
            metrics_only: bool = False,
            scalar_summary: Any | None = None,
        ) -> dict[str, Any]:
            req = cast(dict[str, Any], request)
            self._ensure_request(req, pair["pair_id"])
            fill = pair_fill(
                req, self.plugin.strategy_id, default_price_fill=self.settings.price_fill
            )
            if prepared is None:
                return native(
                    self._template_request(req, fill),
                    through=through,
                    metrics_only=metrics_only,
                    scalar_summary=scalar_summary,
                )
            snapshot, funding_window, marks, series, provenance, benchmark = prepared
            unit, unit_marks = _prepare_daily_pair_unit(
                self.plugin,
                snapshot,
                req.get("parameters", {}),
                fill,
                funding_window,
                marks,
                self.settings,
                through=through,
            )
            actual = size_proof(unit, unit_marks, self.settings, snapshot.contracts)
            # The native proof supplies trusted market/chart/screen metadata only;
            # never retain its decisions, ledger or indicator values.
            template = native(self._template_request(req, fill), through=through, template=True)
            return enrich_sized_payload(
                template, actual, series, pair, provenance, benchmark, builtin=False
            )

        return replay
