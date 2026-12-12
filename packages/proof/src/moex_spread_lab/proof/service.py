"""Service facade for `/api/proof/*`."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

from moex_spread_lab.accounting.position_sizing import SizingOptions, size_proof
from moex_spread_lab.core.settings import DEFAULT_RESEARCH_SETTINGS, ResearchSettings
from moex_spread_lab.core.timeframes import get_timeframe
from moex_spread_lab.core.universe import (
    CALENDAR_UNIVERSE as CALENDAR_UNIVERSE,
)
from moex_spread_lab.core.universe import (
    PAIR_UNIVERSE,
)
from moex_spread_lab.core.w0 import W0Error, run_id
from moex_spread_lab.strategies.funding_carry.proof_funding import (
    FundingWindow,
)
from moex_spread_lab.strategies.pair_screener import (
    ScreenerInputs,
    pair_price_inputs,
)

from .calendar_adapter import calendar_proof as calendar_proof
from .carry_route import funding_inputs
from .pair_plugins import PairPluginRoute
from .pair_route import check_sizing_request, prepare_native, prepare_pair
from .payload_tools import (
    UNIT_QUANTITY,
    benchmark_marks,
    catalog_payload,
    load_instruments,
    mark,
)


def reference_eval() -> bool:
    """Reference vs metrics-only fast path."""
    import os

    return os.environ.get("MOEX_PROOF_REFERENCE_EVAL", "0") == "1"


def _calendar_sizing_unit(
    root: Any, request: Any, unit: Any, through: Any, metrics_only: bool
) -> Any:
    if unit.get("schema_version") == "calendar-proof.v1":
        if through is None:
            unit = calendar_proof(root, request, unit)
        else:
            # Partial (training) replays skip the full _calendar_proof
            # enrichment (run_id, notes, summary) to save per-trial work,
            # but the structural markers size_proof/_Terms need must still
            # be present. `universe` routes _Terms to the native branch;
            # `run_id` is the unit identity fed into proof run_id (unused
            # by _measure, only needed when metrics_only is False).
            unit.setdefault("universe", CALENDAR_UNIVERSE)
            if not metrics_only:
                unit.setdefault(
                    "run_id",
                    run_id(
                        {
                            "selection": unit.get("selection", {}),
                            "daily": unit.get("series", []),
                            "source_hashes": {
                                k: v
                                for k, v in cast(
                                    dict[str, Any], unit.get("provenance") or {}
                                ).items()
                                if isinstance(v, str) and "sha256" in k
                            },
                        }
                    ),
                )
    return unit


def _intent_request(request: Any, registry: Any, settings: Any) -> dict[str, Any]:
    strategy = request.get("strategy", "zscore_mean_reversion")
    selected_plugin = (
        registry.get(strategy) if isinstance(strategy, str) and strategy in registry else None
    )
    default_fill = (
        "same_day_settlement"
        if selected_plugin is not None
        and selected_plugin.supported_fills == ("same_day_settlement",)
        else settings.price_fill
    )
    return {
        **request,
        # The calendar research layer still speaks contracts; a proof always asks for the
        # unit spread and lets funded sizing choose the real count.
        "quantity": UNIT_QUANTITY,
        "slippage_ticks": settings.slippage_ticks,
        **({} if "fill" in request else {"fill": default_fill}),
    }


def prepare_replay(
    service: Any,
    selection: Any,
    calendar: Any,
    settings: ResearchSettings,
) -> Callable[..., dict[str, Any]]:
    """Request-scoped replay of one instrument/strategy with different numeric settings.

    Load the selected inputs once, not the entire registry per trial. Outside this
    request a new session sees refreshed local files. `through` cuts the actual
    simulator input (including carry's tariff reference), not just its output.
    """
    if not isinstance(selection, dict):
        raise W0Error("выбор должен быть объектом")
    selection = cast(dict[str, Any], selection)
    universe = selection.get("universe", CALENDAR_UNIVERSE)
    if universe == PAIR_UNIVERSE:
        from moex_spread_lab.strategies.registry import carry_proof_plugin_ids

        from .strategy_catalog import get_strategy_registry

        registry = get_strategy_registry()
        strategy = selection.get("strategy")
        plugin = (
            registry.get(strategy)
            if isinstance(strategy, str) and strategy in carry_proof_plugin_ids(registry)
            else None
        )
        return service._prepare_pair(selection, settings, carry_plugin=plugin)
    if universe != CALENDAR_UNIVERSE:
        raise W0Error("неизвестная вселенная")
    spec = get_timeframe(settings.timeframe)
    if not spec.supports_calendar:
        raise W0Error(f"{spec.label}: календарный proof не поддерживается на выбранном интервале.")
    calendar = calendar if calendar is not None else service.calendar_data
    cal_cache: dict[str, Any] = {}

    def replay(
        request: Any, through: Any = None, *, metrics_only: bool = False, scalar_summary: Any = None
    ) -> dict[str, Any]:
        effective = {
            **request,
            "timeframe": settings.timeframe,
            **({} if "fill" in request else {"fill": settings.price_fill}),
        }
        payload = calendar.proof(
            effective,
            through=through,
            initial_capital=settings.initial_capital_rub,
            timeframe=settings.timeframe,
            metrics_only=metrics_only,
            sizing_intents=True,
            _cache=cal_cache,
        )
        # The search only needs trades, daily marks and admissions from partial replays.
        return payload if through is not None else calendar_proof(service.root, effective, payload)

    return replay


def prepare_automatic(
    service: Any,
    selection: dict[str, Any],
    calendar: Any,
    settings: ResearchSettings,
    registry: Any,
    strategy: Any,
) -> Callable[..., dict[str, Any]]:
    """Automatic sizing for request-scoped proof replays."""
    replay = service._prepare_replay(
        _intent_request(selection, registry, settings),
        calendar=calendar,
        settings=settings,
    )
    dates, prices = benchmark_marks(service.root / "data/benchmark/lqdt-lineage.json")
    contracts = load_instruments(service.root / "data/w1/current-intake.json")
    marks_cache: dict[str | None, dict[str, float]] = {}
    scan_cols_cache: dict[str | None, Any] = {}

    def sized_replay(
        request: Any,
        through: str | None = None,
        *,
        metrics_only: bool = False,
        scalar_summary: tuple[str, str] | None = None,
        template: bool = False,
    ) -> dict[str, Any]:
        from moex_spread_lab.strategies.registry import carry_proof_plugin_ids

        if strategy in carry_proof_plugin_ids(registry) and (
            not isinstance(request, dict)
            or cast(dict[str, Any], request).get("quantity") not in (None, 1)
        ):
            raise W0Error("Запрос не соответствует подготовленному автоматическому размеру carry.")
        unit = replay(
            _intent_request(request, registry, settings),
            through=through,
            metrics_only=metrics_only,
            **({"template": True} if template else {}),
        )
        unit = _calendar_sizing_unit(service.root, request, unit, through, metrics_only)
        marks = marks_cache.get(through)
        if marks is None:
            if not dates or dates[0] > unit["series"][0]["date"]:
                raise W0Error("Нет отметки LQDT на начало истории.")
            marks = {
                r["date"]: mark(dates, prices, r.get("benchmark_mark_date") or r["date"][:10])
                for r in unit["series"]
            }
            marks_cache[through] = marks
        sized = size_proof(
            unit,
            marks,
            settings,
            contracts,
            options=SizingOptions(
                metrics_only=metrics_only,
                copy_unit=False,
                scan_cache=scan_cols_cache if metrics_only else None,
                scan_key=through,
                scalar_summary=scalar_summary if metrics_only else None,
            ),
        )
        finalize = getattr(replay, "finalize", None)
        # Only the published pair report is rendered; templates stay market-only and
        # training replays stay lean.
        if finalize is None or template or metrics_only:
            return sized
        return cast(Callable[..., dict[str, Any]], finalize)(sized, unit)

    return sized_replay


class ProofService:
    """Facade for /api/proof/*."""

    def __init__(self, root: Path, calendar: Any = None, *, pool_factory: Any = None) -> None:
        self.root = Path(root).resolve()
        self._calendar: Any = calendar
        self._inputs: Any = None
        self._pool: Any = None
        self._pool_factory: Any = pool_factory

    @property
    def calendar_data(self) -> Any:
        if self._calendar is None:
            from moex_spread_lab.strategies.calendar.calendar_spreads import CalendarData

            self._calendar = CalendarData(self.root)
        return self._calendar

    @property
    def screener_inputs(self) -> Any:
        if self._inputs is None:
            self._inputs = ScreenerInputs(self.root)
        return self._inputs

    def close(self) -> None:
        """Shut down cohort worker pool."""
        if self._pool is not None:
            self._pool.shutdown(wait_for=True)
            self._pool = None

    def catalog(self, override: ResearchSettings | None = None) -> dict[str, Any]:
        settings = override if override is not None else ResearchSettings.load(self.root)
        return catalog_payload(self, settings)

    def proof(self, selection: dict[str, Any]) -> dict[str, Any]:
        saved = ResearchSettings.load(self.root)
        result = self.prepare(selection, calendar=self.calendar_data, settings=saved)(selection)
        from moex_spread_lab.data.lake.inputs_manifest import read_inputs_manifest
        from moex_spread_lab.strategies.mart_sources import active_mart

        manifest = read_inputs_manifest(self.root)
        mart = active_mart(self.root) if manifest is None else None
        manifest_sha = (
            manifest.get("manifest_sha256")
            if manifest is not None
            else (mart.provenance.inputs_manifest_sha256 if mart is not None else None)
        )
        if manifest_sha is not None and "manifest_sha256" not in result:
            result = {**result, "manifest_sha256": manifest_sha}
        return result

    def prepare(
        self,
        selection: Any,
        *,
        calendar: Any = None,
        settings: ResearchSettings = DEFAULT_RESEARCH_SETTINGS,
    ) -> Callable[..., dict[str, Any]]:
        if not isinstance(selection, dict):
            raise W0Error("выбор должен быть объектом")
        selection = cast(dict[str, Any], selection)
        from moex_spread_lab.strategies.registry import daily_pair_proof_plugin_ids

        from .strategy_catalog import get_strategy_registry

        registry = cast(Any, get_strategy_registry())
        strategy = selection.get("strategy")
        if isinstance(strategy, str) and strategy in daily_pair_proof_plugin_ids(registry):
            check_sizing_request(selection)
            return self._prepare_daily_pair_plugin(selection, settings, registry.get(strategy))
        return self._prepare_native(selection, calendar=calendar, settings=settings)

    def _prepare_native(
        self,
        selection: dict[str, Any],
        *,
        calendar: Any = None,
        settings: ResearchSettings = DEFAULT_RESEARCH_SETTINGS,
    ) -> Callable[..., dict[str, Any]]:
        """Prepare a built-in-engine replay, bypassing adapter routing."""
        return prepare_native(self, selection, calendar=calendar, settings=settings)

    def _prepare_automatic(
        self,
        selection: Any,
        calendar: Any,
        settings: ResearchSettings,
        registry: Any,
        strategy: Any,
    ) -> Callable[..., dict[str, Any]]:
        return prepare_automatic(self, selection, calendar, settings, registry, strategy)

    def _prepare_replay(
        self,
        selection: Any,
        *,
        calendar: Any = None,
        settings: ResearchSettings = DEFAULT_RESEARCH_SETTINGS,
    ) -> Callable[..., dict[str, Any]]:
        return prepare_replay(self, selection, calendar, settings)

    def _prepare_pair(
        self,
        selection: dict[str, Any],
        settings: ResearchSettings,
        *,
        carry_plugin: Any = None,
    ) -> Callable[..., dict[str, Any]]:
        return prepare_pair(self, selection, settings, carry_plugin)

    def _prepare_daily_pair_plugin(
        self, selection: dict[str, Any], settings: ResearchSettings, plugin: Any
    ) -> Callable[..., dict[str, Any]]:
        """Pair-plugin route."""
        return PairPluginRoute(self, selection, settings, plugin).prepare()

    def _price_inputs(
        self, inputs: Any, pair: Any, funding: Any, validation_percent: float, timeframe: str = "1d"
    ) -> tuple[Any, Any, Any, dict[str, Any]]:
        series, book = pair_price_inputs(inputs, pair, funding, timeframe=timeframe)
        rows = list(cast(list[dict[str, Any]], series["rows"]))
        if len(rows) < 2:
            raise W0Error("fewer than two priced common observations")
        if book is None:
            return series, rows, None, {}
        p = cast(dict[str, Any], pair)
        window = FundingWindow(
            book,
            (r["date"] for r in rows),
            validation_percent,
            support=series["provenance"].get("history_support"),
        )
        hashes = cast(dict[str, Any], funding.source(p["pair_id"], p["near"])["source"])[
            "raw_response_sha256"
        ]
        return (
            series,
            rows,
            window,
            {
                "near_funding_history_sha256": hashes,
                **(
                    {"history_support": series["provenance"]["history_support"]}
                    if "history_support" in series["provenance"]
                    else {}
                ),
            },
        )

    def _funding_inputs(
        self, inputs: Any, pair: Any, funding: Any, validation_percent: float
    ) -> Any:
        return funding_inputs(inputs, pair, funding, validation_percent)


# Typed internal exports used by other proof modules.
shared_benchmark_marks = benchmark_marks
shared_mark = mark
