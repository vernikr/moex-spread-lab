"""Request-scoped pair replay: one canonical intent-to-accounting pipeline.

`prepare_pair` owns input preparation and validation for the built-in
pair strategies and trusted carry plugins. A price strategy is replayed by its registered
`StrategyPlugin` through `pair_price_intents.v1`, priced and accounted independently of the
plugin, and rendered with the built-in provenance (`trust_tier="builtin"`).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, cast

from moex_spread_lab.core.contracts import (
    StrategyIntentRun,
    WindowSnapshot,
    plugin_is_builtin,
)
from moex_spread_lab.core.liquidity import LiquidityUnavailableError
from moex_spread_lab.core.settings import DEFAULT_RESEARCH_SETTINGS, ResearchSettings
from moex_spread_lab.core.timeframes import get_timeframe
from moex_spread_lab.core.universe import PAIR_UNIVERSE
from moex_spread_lab.core.w0 import W0Error
from moex_spread_lab.strategies import PRICE_FILLS, pair_fill
from moex_spread_lab.strategies.funding_carry.proof_funding import ProofFunding
from moex_spread_lab.strategies.mart_sources import mart_input_hashes
from moex_spread_lab.strategies.pair_mean_reversion.engine import AnalyticsError
from moex_spread_lab.strategies.pair_screener import (
    _pair,
    _parameters,
    execution_settings,
    pair_price_inputs,
)
from moex_spread_lab.strategies.pair_screener import (
    catalog as _pair_catalog,
)
from moex_spread_lab.strategies.registry import builtin_pair_strategies

from .carry_payload import run_carry
from .ledger_blocks import chart_rows, sizing_unit, unit_intents
from .market_window import ReplaySpec, cached, chart_signal_z, effective_through, resolve_window
from .pair_payload import full_payload, merge_pair_series_row
from .pair_plugin_accounting import prepare_daily_pair_unit as _prepare_unit
from .payload_tools import benchmark_marks, load_instruments, sha256_bytes
from .request_validation import check_sizing_request
from .sized_payload import enrich_sized_payload


def prepare_native(
    service: Any,
    selection: dict[str, Any],
    *,
    calendar: Any = None,
    settings: ResearchSettings = DEFAULT_RESEARCH_SETTINGS,
) -> Callable[..., dict[str, Any]]:
    """Prepare a built-in replay without the plugin-route request translation."""
    check_sizing_request(selection)
    from .strategy_catalog import get_strategy_registry

    registry = cast(Any, get_strategy_registry())
    return service._prepare_automatic(
        selection, calendar, settings, registry, selection.get("strategy")
    )


def _native_gates(spec: ReplaySpec, rows: int, margin_pair: float) -> None:
    """Built-in screening order: too short a window, then the unit-margin capital gate."""
    if rows < 2:
        raise AnalyticsError("fewer than two pair timestamps with benchmark marks")
    capital = float(spec.execution["initial_capital_rub"])
    if not spec.execution.get("sizing_intents") and margin_pair > capital:
        raise AnalyticsError(
            f"ГО для выбранного размера ({margin_pair:.2f} ₽) превышает "
            f"стартовый капитал ({capital:.2f} ₽). Допуск по стресс-тесту не пополняет счёт."
        )


def _snapshot(spec: ReplaySpec) -> tuple[WindowSnapshot, dict[str, float]]:
    """Uncut plugin window and benchmark marks; the accounting applies the cut itself.

    With a liquid plan the rows before L stay in the window as warmup; the plugin
    starts deciding at the liquid start (resolved over the analysis rows).
    """
    series = spec.prepared[0]
    snapshot = WindowSnapshot(
        universe=PAIR_UNIVERSE,
        pair=spec.pair["pair_id"],
        timeframe=series["timeframe"],
        near=spec.pair["near"],
        far=spec.pair["far"],
        rows=series["rows"],
        contracts=series["contracts"],
        extra=(
            {}
            if spec.liquid is None
            else {
                "liquid_start_session": (
                    spec.liquid.first_key if spec.liquid.exact else spec.liquid.period.first_session
                ),
                "liquid_start_exact": spec.liquid.exact,
                "liquid_end_session": (
                    spec.liquid.last_key if spec.liquid.exact else spec.liquid.period.last_session
                ),
            }
        ),
    )
    return snapshot, {row["date"]: row["benchmark_price"] for row in series["rows"]}


class _NoIntents:
    """Position-neutral intent source: renders the shared chart/market payload template."""

    strategy_id = "mean_reversion"
    supported_fills = tuple(PRICE_FILLS)

    def validate_parameters(self, params: dict[str, Any], _context: Any) -> dict[str, Any]:
        return params

    def evaluate_intents(self, _window: Any, params: dict[str, Any], fill: str) -> Any:
        return StrategyIntentRun(self.strategy_id, fill, params, ())


_TEMPLATE_SOURCE = _NoIntents()


def pair_template_payload(spec: ReplaySpec) -> dict[str, Any]:
    """Market-window payload with no decisions, for adapters that account their own intents."""
    return builtin_pair_proof(spec, template=True)


def _unit_rows(unit: dict[str, Any], template_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Chart rows of the market window merged with the unit-scale daily funding journal."""
    journal = {row["date"]: row for row in unit["series"]}
    rows: list[dict[str, Any]] = []
    for raw in template_rows:
        entry = journal.get(raw["date"], {})
        merged = merge_pair_series_row(raw, entry, builtin=True)
        merged["funding_rub"] = entry.get("funding_rub")
        merged["funding_contracts"] = entry.get("funding_contracts", 0)
        rows.append(merged)
    return rows


def _liquid_provenance(spec: ReplaySpec) -> dict[str, Any]:
    if spec.liquid is None:
        return {}
    plan = spec.liquid
    return {
        "liquid_window": {
            "period": plan.period.variant,
            "first_session": plan.period.first_session,
            "last_session": plan.period.last_session,
            "warmup_bars": plan.warmup,
            "warmup_start_index": plan.warmup_start,
            "first_index": plan.first_index,
            "last_index": plan.last_index,
            "score": plan.period.score,
            "liquidity_timeframe": plan.liquidity_timeframe,
            "exact_bounds": plan.exact,
            "first_key": plan.first_key or plan.period.first_session,
            "last_key": plan.last_key or plan.period.last_session,
            "r_t_sha256": plan.r_t_sha256,
        }
    }


def builtin_pair_proof(
    spec: ReplaySpec, *, metrics_only: bool = False, template: bool = False
) -> dict[str, Any]:
    """Replay a built-in pair price strategy through its plugin intents and shared accounting."""
    cache = cast(dict[str, Any], spec.cache)
    window = resolve_window(spec)
    _native_gates(spec, len(window.analysis_rows), window.margin_pair)
    execution, provenance = spec.execution, spec.prepared[3]
    snapshot, marks = cached(cache, "snapshot", lambda: _snapshot(spec))
    unit, _ = _prepare_unit(
        cast(Any, _TEMPLATE_SOURCE if template else cache["plugin"]),
        snapshot,
        dict(spec.params),
        execution["fill"],
        window.funding_window,
        marks,
        cache["settings"],
        through=effective_through(spec),
        enforce_compatibility=False,
        isolate=False,
        memo=cache.setdefault("unit_rows", {}),
    )
    if metrics_only:
        return sizing_unit(window, unit, provenance)
    neutral = cached(cache["series"], spec.through, lambda: chart_rows(window, {}))
    if not template:
        z = chart_signal_z(window, int(spec.params["lookback"]), PRICE_FILLS[execution["fill"]][0])
        neutral = [{**row, "signal_z": z.get(row["date"])} for row in neutral]
    # Only the market skeleton is built here: `position_sizing.size_proof` fills the
    # trades, the journal and the account curve of every proof, so no unit account
    # (fixed or otherwise) is ever assembled in this module.
    payload = full_payload(
        window,
        (_unit_rows(unit, neutral), [], [], 0.0),
        (0.0, 0.0, 0.0),
        {
            **window.series["provenance"],
            **(spec.prepared[4] or {}),
            **provenance,
            **(window.evidence.provenance if window.evidence else {}),
            **unit["provenance"],
            **(_liquid_provenance(spec)),
        },
    )
    # Adapters that only need the chart/market template never get intents to size.
    if not template:
        payload["trades"] = unit_intents(unit)
    return payload


def _plugin_parameters(plugin: Any, request: Any, pair: Any, settings: Any) -> dict[str, Any]:
    """Validate trusted-plugin parameters against the schema it declares."""
    from copy import deepcopy

    from moex_spread_lab.core.contracts import InstrumentContext
    from moex_spread_lab.strategies.parameter_validation import validate_parameter_map

    context = InstrumentContext(
        universe=PAIR_UNIVERSE, pair=pair["pair_id"], timeframe=settings.timeframe
    )
    schema = plugin.parameter_schema(context)
    clean = validate_parameter_map(request.get("parameters", {}), schema)
    params = validate_parameter_map(plugin.validate_parameters(deepcopy(clean), context), schema)
    if params != clean or any(not param.contains(params[param.name]) for param in schema):
        raise W0Error("Параметры carry-плагина не соответствуют объявленной схеме.")
    return params


def _validate_pair_data(
    inputs: Any, pair: Any, funding: Any, proof_strategy: Any, settings: ResearchSettings
) -> None:
    tf = get_timeframe(settings.timeframe)
    if not tf.supports_pair_proof:
        raise W0Error(f"{tf.label}: pair-proof не поддерживается.")
    catalog = _pair_catalog(
        inputs,
        registry=(pair,),
        funding=funding,
        timeframe=settings.timeframe,
    )
    entry = cast(dict[str, Any], catalog["pairs"][0])
    if not cast(dict[str, Any], entry["proof_strategies"]).get(proof_strategy):
        raise W0Error(cast(str, cast(dict[str, Any], entry["data_reasons"])[proof_strategy]))


def _validate_pair_request(request: Any, strategy: Any, pair: Any) -> None:
    req = cast(dict[str, Any], request)
    if (
        req.get("strategy") != strategy
        or req.get("pair") != cast(dict[str, Any], pair)["pair_id"]
        or req.get("universe", PAIR_UNIVERSE) != PAIR_UNIVERSE
    ):
        raise W0Error("Запрос не соответствует подготовленному окну стратегии.")


def _validate_carry_result(result: Any, carry_plugin: Any, metrics_only: bool) -> None:
    # Built-in engines keep their native payload shape; drop-ins carry the marker even
    # when they subclass a built-in plugin and inherit its trust tier.
    if carry_plugin is None or plugin_is_builtin(carry_plugin):
        return
    res = cast(dict[str, Any], result)
    res["accounting_policy"] = "carry_settlement.v1"
    # This adapter output is a unit intent journal, not the published account.
    # Repeated unit intents can accumulate harmless sub-kopeck display deltas;
    # shared sizing rebuilds and strictly reconciles the final trade/ledger cash.


class PairReplay:
    """Request-scoped pair replay plus the renderer of its published report.

    Price strategies publish the sized journal over their own market skeleton, so the
    route owns both halves: the replay that produces the intent unit and the finalizer
    that turns the sized account into the shared payload.
    """

    __slots__ = ("_replay", "finalize")

    def __init__(
        self,
        replay: Callable[..., dict[str, Any]],
        finalize: Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]] | None,
    ) -> None:
        self._replay = replay
        self.finalize = finalize

    def __call__(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return self._replay(*args, **kwargs)


def _replay_once(spec: ReplaySpec, price_strategy: bool, metrics_only: bool) -> dict[str, Any]:
    """Dispatch a prepared spec to its canonical replay pipeline."""
    if price_strategy:
        return builtin_pair_proof(spec, metrics_only=metrics_only)
    return run_carry(spec, metrics_only=metrics_only)


def _pair_source_hashes(inputs: Any) -> dict[str, Any]:
    mart_hashes = mart_input_hashes(inputs.root)
    if mart_hashes is not None:
        return dict(mart_hashes)
    return {
        "benchmark_sha256": sha256_bytes(inputs.benchmark),
        "contracts_sha256": sha256_bytes(inputs.contracts),
        "historical_contracts_sha256": sha256_bytes(
            inputs.contracts.parent / "historical-contracts.json"
        ),
    }


class LiquidPlanner:
    """Liquid `[L,R]` plans for one pair request: one per decision delay, other timeframes read once."""

    def __init__(self, inputs: Any, funding: Any, pair: dict[str, Any]) -> None:
        self._inputs = inputs
        self._funding = funding
        self._pair = pair
        self._plans: dict[int, Any] = {}
        self._liquidity: dict[str, Any] = {}

    def _liquidity_series(self, timeframe: str) -> Any:
        """Normalized rows at the liquidity timeframe; missing data is unavailable, never a fallback."""
        if timeframe not in self._liquidity:
            try:
                series, _ = pair_price_inputs(
                    self._inputs, self._pair, self._funding, timeframe=timeframe
                )
            except (W0Error, OSError) as exc:
                raise LiquidityUnavailableError(
                    f"liquidity timeframe {timeframe} data is missing for this pair"
                ) from exc
            self._liquidity[timeframe] = series
        return self._liquidity[timeframe]

    def plan_for(
        self,
        prepared: tuple[Any, ...],
        settings: ResearchSettings,
        plugin: Any,
        price_strategy: bool,
        fill: str,
    ) -> Any:
        """Liquid plan for this fill's decision delay (warmup depends on it); None = full history."""
        if settings.liquidity_period == "full":
            return None
        if not price_strategy:
            raise W0Error("Ликвидный период пока не поддерживается для стратегий фандинга.")
        from .liquid_window import plan_from_series
        from .strategy_catalog import get_strategy_axes, get_strategy_registry

        delay, _ = PRICE_FILLS[fill]
        if delay not in self._plans:
            series = prepared[0]
            other = None
            if settings.liquidity_timeframe not in ("global", series["timeframe"]):
                other = self._liquidity_series(settings.liquidity_timeframe)
            axes = get_strategy_axes(get_strategy_registry())[plugin.strategy_id]
            self._plans[delay] = plan_from_series(
                series,
                other,
                self._pair["near"],
                self._pair["far"],
                settings,
                axes,
                delay,
            )
        return self._plans[delay]


def _plan_cache(
    base_cache: dict[str, Any], plan_caches: dict[Any, dict[str, Any]], plan_key: Any
) -> dict[str, Any]:
    """The request cache for one liquid plan key, created on first use."""
    if plan_key not in plan_caches:
        plan_caches[plan_key] = {
            **base_cache,
            "through": {},
            "z": {},
            "series": {},
            "funding_through": {},
        }
    return plan_caches[plan_key]


def prepare_pair(
    service: Any,
    selection: dict[str, Any],
    settings: ResearchSettings,
    carry_plugin: Any,
) -> Callable[..., dict[str, Any]]:
    """Prepare a request-scoped pair replay over directly imported canonical hooks."""
    pair = _pair(selection.get("pair"))
    near, far = pair["near"], pair["far"]
    strategy = selection.get("strategy")
    if not isinstance(strategy, str) or (
        strategy not in builtin_pair_strategies() and carry_plugin is None
    ):
        raise W0Error("неизвестная стратегия")
    proof_strategy = "funding_only" if carry_plugin is not None else strategy
    inputs = service.screener_inputs
    funding = ProofFunding(inputs)
    _validate_pair_data(inputs, pair, funding, proof_strategy, settings)

    instruments = load_instruments(inputs.contracts)
    terms = {secid: instruments.get(secid, {}) for secid in (near, far)}
    dates, prices = benchmark_marks(inputs.benchmark)
    price_strategy = strategy == "mean_reversion"
    prepared = (
        service._price_inputs(
            inputs, pair, funding, settings.validation_percent, settings.timeframe
        )
        if price_strategy
        else service._funding_inputs(inputs, pair, funding, settings.validation_percent)
    )
    # Reuse immutable input hashes throughout this request's search trials.
    source_hashes = _pair_source_hashes(inputs)
    prepared = (*prepared, source_hashes)
    base_cache: dict[str, Any] = {"carry_plugin": carry_plugin, "settings": settings}
    if price_strategy:
        from .strategy_catalog import get_strategy_registry

        base_cache["plugin"] = cast(Any, get_strategy_registry()).get(strategy)
    # One cache per liquid plan: every derived value depends on the cut window.
    plan_caches: dict[Any, dict[str, Any]] = {}

    def cache_for(plan_key: Any) -> dict[str, Any]:
        return _plan_cache(base_cache, plan_caches, plan_key)

    liquid_planner = LiquidPlanner(inputs, funding, pair)

    last: dict[str, Any] = {}

    def replay(
        request: Any,
        through: Any = None,
        *,
        metrics_only: bool = False,
        scalar_summary: Any = None,
        template: bool = False,
    ) -> dict[str, Any]:
        execution = {
            "slippage_ticks": execution_settings(request)["slippage_ticks"],
            "sizing_intents": True,
            "fill": pair_fill(request, strategy, default_price_fill=settings.price_fill),
            "initial_capital_rub": settings.initial_capital_rub,
        }
        _validate_pair_request(request, strategy, pair)
        params = (
            _parameters(request, strategy)
            if carry_plugin is None
            else _plugin_parameters(carry_plugin, request, pair, settings)
        )
        liquid = liquid_planner.plan_for(
            prepared,
            settings,
            base_cache.get("plugin"),
            price_strategy,
            cast(str, execution["fill"]),
        )
        spec = ReplaySpec(
            inputs=inputs,
            pair=pair,
            execution=execution,
            params=params,
            terms=terms,
            prepared=prepared,
            through=through,
            cache=cache_for(None if liquid is None else (liquid.first_index, liquid.last_index)),
            benchmark_dates=dates,
            benchmark_prices=prices,
            liquid=liquid,
        )
        last["spec"] = spec
        if template:
            return pair_template_payload(spec)
        result = _replay_once(spec, price_strategy, metrics_only)
        _validate_carry_result(result, carry_plugin, metrics_only)
        return result

    def finalize(sized: dict[str, Any], template_payload: dict[str, Any]) -> dict[str, Any]:
        """Publish the sized journal over this route's own market skeleton."""
        spec = cast(ReplaySpec, last["spec"])
        return enrich_sized_payload(
            template_payload,
            sized,
            resolve_window(spec).series,
            spec.pair,
            spec.prepared[3],
            (spec.benchmark_dates or [], spec.benchmark_prices or {}),
            builtin=True,
        )

    # The carry route publishes its own settlement payload; only the built-in price
    # route renders the sized journal over a market skeleton.
    return PairReplay(replay, finalize if price_strategy else None)
