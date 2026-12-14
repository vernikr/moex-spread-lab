"""Calendar-spread proof execution and parameter/liquidity validation."""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from typing import Any, TypedDict, cast

from moex_spread_lab.accounting.costs import tariff_profile
from moex_spread_lab.core.constants import (
    DEFAULT_MEAN_REVERSION_ENTRY_Z,
    DEFAULT_MEAN_REVERSION_EXIT_Z,
)
from moex_spread_lab.core.contracts import InstrumentContext, WindowSnapshot
from moex_spread_lab.core.liquidity import (
    LiquidityUnavailableError,
    liquid_sub_period,
    session_indices,
    spread_liquidity_bars,
)
from moex_spread_lab.core.settings import DEFAULT_INITIAL_CAPITAL_RUB
from moex_spread_lab.core.universe import CALENDAR_UNIVERSE
from moex_spread_lab.core.w0 import W0Error

from ..calendar_eval import FILLS, account_trades
from ..registry import StrategyRegistry
from .catalog_builder import build_1d_catalog, build_h1_catalog, enrich_proof_window_and_notes
from .contracts import ASSETS, STRATEGIES, zscore_options
from .intents import calendar_intent_trades
from .proof_payload import build_proof_payload


def _prepare_daily_eligibility(
    rows: list[dict[str, Any]], fill: str = "close"
) -> list[dict[str, Any]]:
    """Annotate calendar rows with the eligibility flags the intent verifier rebinds against."""
    prepared: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        open_missing = fill == "open" and item.get("has_open_quote") is False
        if item.get("volume_eligible") is None:
            item["volume_eligible"] = (item.get("min_volume") or 0) > 0
        # Signal/quote eligibility is intentionally independent of turnover.
        # Shared accounting receives the raw volumes and records any capped skip.
        if item.get("signal_eligible") is None:
            item["signal_eligible"] = True
        if item.get("entry_eligible") is None:
            item["entry_eligible"] = not open_missing
        elif open_missing:
            item["entry_eligible"] = False
        if item.get("exit_eligible") is None:
            item["exit_eligible"] = not open_missing
        elif open_missing:
            item["exit_eligible"] = False
        prepared.append(item)
    return prepared


class CalendarMarket(TypedDict):
    """Runtime knobs the snapshot needs beyond the market data itself."""

    capital: float
    slippage: float
    native_order: bool
    assets: dict[str, dict[str, Any]]
    shared_cache: tuple[dict[Any, Any] | None, Any]


def intent_snapshot(
    window: dict[str, Any],
    rows: list[dict[str, Any]],
    *,
    asset: str,
    pair: str,
    timeframe: str,
    market: CalendarMarket,
) -> WindowSnapshot:
    """Build the defensive market snapshot a calendar plugin evaluates its intents on."""
    z_cache, z_cache_key = market["shared_cache"]
    return WindowSnapshot(
        universe=CALENDAR_UNIVERSE,
        pair=pair,
        asset=asset,
        timeframe=timeframe,
        rows=tuple(rows),
        near=window.get("near", ""),
        far=window.get("far", ""),
        initial_capital_rub=market["capital"],
        slippage_ticks=market["slippage"],
        native_spread_order=market["native_order"],
        extra={
            "monthly": bool(market["assets"][asset].get("monthly")),
            "convergence": bool(market["assets"][asset].get("convergence")),
            # Shared with plugin intents to keep cache telemetry and repeated-trial behaviour consistent.
            "z_cache": z_cache,
            "z_cache_key": z_cache_key,
        },
    )


def _build_h1_eligible_rows(
    window: dict[str, Any], fill: str
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Annotate hourly quote causality without applying an entry-volume policy."""
    is_open = fill == "open"
    h1_rows: list[dict[str, Any]] = []
    for src in window["rows"]:
        row = dict(src)
        open_quote_ok = bool(row.get("has_open_quote", True))
        fill_ok = open_quote_ok if is_open else True
        row["signal_eligible"] = True
        row["entry_eligible"] = fill_ok
        row["exit_eligible"] = fill_ok
        h1_rows.append(row)
    if len(h1_rows) < 2:
        raise W0Error("fewer than two priced hourly observations")
    return {**window, "rows": h1_rows}, h1_rows


def _instrument_context(asset: str, pair: str, timeframe: str) -> InstrumentContext:
    return InstrumentContext(
        universe=CALENDAR_UNIVERSE,
        pair=pair,
        asset=asset,
        timeframe=timeframe,
        monthly=bool(ASSETS[asset].get("monthly")),
        convergence=bool(ASSETS[asset].get("convergence")),
    )


def _validate_plugin_params(
    asset: str,
    pair: str,
    timeframe: str,
    strategy: str,
    raw_params: Any,
    registry: StrategyRegistry,
) -> dict[str, Any]:
    if not isinstance(raw_params, Mapping):
        raise W0Error("Некорректные параметры плагина.")
    raw_map = cast(Mapping[str, Any], raw_params)
    context = _instrument_context(asset, pair, timeframe)
    plugin = registry.get(strategy)
    if plugin.requires_daily_bars and timeframe != "1d":
        raise W0Error("Плагин поддерживает только дневные данные.")
    schema = plugin.parameter_schema(context)
    names = [spec.name for spec in schema]
    if (
        len(names) != len(set(names))
        or not any(spec.tunable for spec in schema)
        or set(raw_map) - set(names)
    ):
        raise W0Error("Некорректная схема параметров плагина.")
    plugin_params: Any = plugin.validate_parameters(dict(raw_map), context)
    if not isinstance(plugin_params, dict):
        raise W0Error("Некорректные параметры плагина.")
    plugin_params = cast(dict[str, Any], plugin_params)
    if set(plugin_params) != set(names) or any(
        not spec.contains(plugin_params[spec.name]) for spec in schema
    ):
        raise W0Error("Некорректные параметры плагина.")
    return plugin_params


def _prepare_analysis_rows(
    window: dict[str, Any],
    scope: tuple[Any, ...],
    fill: str,
    through: str | None,
    cache: dict[str, Any] | None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    timeframe = scope[2]
    if timeframe == "1h":
        h1_cache = cache.setdefault("h1", {}) if cache is not None else None
        h1_key = (*scope, through, fill)
        if h1_cache is not None and h1_key in h1_cache:
            return h1_cache[h1_key]
        res_window, res_rows = _build_h1_eligible_rows(window, fill)
        prepared = _prepare_daily_eligibility(res_rows)
        if h1_cache is not None:
            h1_cache[h1_key] = (res_window, prepared)
        return res_window, prepared
    elig_cache = cache.setdefault("daily_eligible", {}) if cache is not None else None
    elig_key = (*scope, through, fill)
    if elig_cache is not None and elig_key in elig_cache:
        return window, elig_cache[elig_key]
    analysis_rows = _prepare_daily_eligibility(window["rows"], fill)
    if len(analysis_rows) < 2:
        raise W0Error("fewer than two priced calendar-spread observations")
    if elig_cache is not None:
        elig_cache[elig_key] = analysis_rows
    return {**window, "rows": analysis_rows}, analysis_rows


def _resolve_calendar_params(
    asset: str,
    pair: str,
    timeframe: str,
    strategy: str,
    raw_params: Any,
    registry: StrategyRegistry,
) -> tuple[dict[str, Any], float, dict[str, Any]]:
    """Resolve the parameter envelope and the validated plugin map for one proof replay."""
    plugin_params = _validate_plugin_params(asset, pair, timeframe, strategy, raw_params, registry)
    options = {
        "entry_z": DEFAULT_MEAN_REVERSION_ENTRY_Z,
        "exit_z": DEFAULT_MEAN_REVERSION_EXIT_Z,
        **zscore_options(asset),
    }
    for key in ("entry_z", "exit_z", "window"):
        if key in plugin_params:
            options[key] = plugin_params[key]
    if strategy not in STRATEGIES:
        options.update(plugin_params)
    options["window"] = int(options["window"])
    threshold = float(plugin_params.get("threshold_pp", 1.0))
    return options, threshold, plugin_params


def liquid_key(liquidity: Mapping[str, Any] | None) -> tuple[Any, ...] | None:
    """Cache-key component: a liquid run must never reuse a full-history cache entry."""
    if not liquidity or liquidity.get("variant", "full") == "full":
        return None
    return (
        str(liquidity["variant"]),
        float(liquidity["entry_volume_cap_percent"]),
        float(liquidity["initial_capital"]),
        int(liquidity["warmup_bars"]),
    )


def spread_row_volume(row: Mapping[str, Any]) -> float | None:
    """The calendar spread's own volume for one row, or None when absent (never leg volume)."""
    value = row.get("spread_volume", row.get("min_volume"))
    return None if value is None else float(value)


def liquid_rows(
    window: Mapping[str, Any],
    rows: list[dict[str, Any]],
    liquidity: Mapping[str, Any] | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any] | None]:
    """Signal rows (warm-up before L, then [L, R]) and account rows (exactly [L, R]).

    The liquidity series is the calendar spread's own native volume against the catalog
    margin (the one formula shared with pairs). A window without native spread volume
    cannot be scored, so the liquid period is unavailable; there is no fallback.
    """
    if not liquidity or liquidity.get("variant", "full") == "full":
        return rows, rows, None
    # Daily windows carry no flag: the existing convention treats them as native (default True).
    # Daily rows store the spread's own VOLUME under ``min_volume`` (study.py); the ledger
    # reads the same value through ``spread_volume`` with that fallback, so one rule holds.
    if not window.get("has_native_spread_volume", True):
        raise LiquidityUnavailableError(
            "calendar window has no native spread volume; the liquid sub-period is unavailable"
        )
    if not any(spread_row_volume(row) is not None for row in rows):
        raise LiquidityUnavailableError(
            "calendar window has no native spread volume; the liquid sub-period is unavailable"
        )
    variant = str(liquidity["variant"])
    scoring = [
        {**row, "spread_volume": spread_row_volume(row), "session_date": str(row["date"])[:10]}
        for row in rows
    ]
    bars = spread_liquidity_bars(
        scoring,
        initial_capital_rub=float(liquidity["initial_capital"]),
        entry_volume_cap_percent=float(liquidity["entry_volume_cap_percent"]),
        variant=variant,
    )
    period = liquid_sub_period(bars, variant=variant)
    first, last = session_indices([str(row["date"])[:10] for row in rows], period)
    warmup = int(liquidity["warmup_bars"])
    warm_first = max(0, first - warmup)
    account = rows[first : last + 1]
    if len(account) < 2:
        raise LiquidityUnavailableError("liquid sub-period has fewer than two observations")
    summary: dict[str, Any] = {
        "period": variant,
        "first_session": period.first_session,
        "last_session": period.last_session,
        "warmup_bars": warmup,
        "warmup_start_index": warm_first,
        "first_index": first,
        "last_index": last,
        "score": period.score,
        "liquidity_timeframe": str(liquidity.get("timeframe", "global")),
        "exact_bounds": True,
        "first_key": str(rows[first]["date"]),
    }
    return rows[warm_first : last + 1], account, summary


def _account_scope(
    window: dict[str, Any],
    account_rows: list[dict[str, Any]],
    benchmark_dates: list[Any],
    liquid: dict[str, Any] | None,
) -> tuple[dict[str, Any], list[Any]]:
    """Account window and benchmark dates: the whole window, or exactly [L, R] when liquid."""
    if liquid is None:
        return window, benchmark_dates
    first_day = str(account_rows[0]["date"])[:10]
    last_day = str(account_rows[-1]["date"])[:10]
    account_window = {
        **window,
        "rows": account_rows,
        "first_date": account_rows[0]["date"],
        "last_date": account_rows[-1]["date"],
    }
    dates = [d for d in benchmark_dates if first_day <= str(d)[:10] <= last_day]
    return account_window, dates


def execute_calendar_proof(
    data: dict[str, Any],
    window: dict[str, Any],
    req: dict[str, Any],
) -> dict[str, Any]:
    asset: str = req["asset"]
    pair: str = req["pair"]
    timeframe: str = req["timeframe"]
    strategy: str = req["strategy"]
    fill_label: str = req["fill_label"]
    slippage: float = req["slippage"]
    registry: StrategyRegistry = req["registry"]
    through: str | None = req.get("through")
    initial_capital: float = req.get("initial_capital", DEFAULT_INITIAL_CAPITAL_RUB)
    metrics_only: bool = bool(req.get("metrics_only", False))
    cache: dict[str, Any] | None = req.get("cache")

    fill = next(f for label, _delay, f in FILLS if label == fill_label)
    # Built-in calendar plugins declare the same adapter as external ones, so they join the
    # intent pipeline while still being handed exactly this parameter map: their own schema fills
    # any default (window, entry_z, exit_z, threshold_pp) before the intents are produced.
    options, threshold, plugin_params = _resolve_calendar_params(
        asset, pair, timeframe, strategy, req.get("raw_params", {}), registry
    )
    profile = {**tariff_profile(slippage), "tariff_group": ASSETS[asset]["group"]}
    scope = (asset, pair, timeframe, window.get("first_date"), window.get("last_date"))
    z_cache = cache.setdefault("z", {}) if cache is not None else None
    lkey = liquid_key(req.get("liquidity"))
    z_cache_key = (*scope, through, fill, lkey)
    window, analysis_rows = _prepare_analysis_rows(window, scope, fill, through, cache)
    signal_rows, account_rows, liquid = liquid_rows(window, analysis_rows, req.get("liquidity"))
    # Signals may use warm-up history before L; trades, account, marks and metrics are [L, R].
    signal_window = window if liquid is None else {**window, "rows": signal_rows}
    account_window, benchmark_dates = _account_scope(
        window, account_rows, data["benchmark_dates"], liquid
    )
    native_order = bool(window.get("native_spread_order", True))
    snapshot = intent_snapshot(
        signal_window,
        signal_rows,
        asset=asset,
        pair=pair,
        timeframe=timeframe,
        market={
            "capital": initial_capital,
            "slippage": slippage,
            "native_order": native_order,
            "assets": ASSETS,
            "shared_cache": (z_cache, z_cache_key),
        },
    )
    plugin = registry.get(strategy)
    verdict = plugin.check_compatibility(deepcopy(snapshot))
    if not verdict.compatible:
        raise W0Error(verdict.reason or "Плагин несовместим с выбранным окном.")
    per_pair = {pair: calendar_intent_trades(plugin, snapshot, plugin_params, fill_label)}
    if liquid is not None:
        start = str(account_rows[0]["date"])
        per_pair = {pair: [t for t in per_pair[pair] if str(t["entry"]["date"]) >= start]}
    if metrics_only:
        account: dict[str, Any] = {
            "trade_list": [
                {
                    "direction": item["direction"],
                    "signal": item["signal"],
                    "reason": item["reason"],
                    "entry_row": item["entry"],
                    "exit_row": item["exit"],
                }
                for item in per_pair[pair]
            ]
        }
    else:
        account = account_trades(
            fill_label,
            per_pair,
            data["benchmark"],
            profile,
            native_spread=native_order,
            benchmark_dates=benchmark_dates,
            terms=data["terms"][asset],
            window_rows={pair: account_window["rows"]},
        )
    series_cache = cache.setdefault("series", {}) if (cache is not None and metrics_only) else None
    series_key = (*scope, through, fill, lkey) if timeframe == "1h" else (*scope, through, lkey)
    payload = build_proof_payload(
        account_window,
        account,
        {
            "asset": asset,
            "strategy": strategy,
            "fill_label": fill_label,
            "options": options,
            "threshold": threshold,
            "slippage": slippage,
            "terms": data["terms"][asset],
            "initial_capital": initial_capital,
        },
        metrics_only=metrics_only,
        series_cache=series_cache,
        series_key=series_key,
    )
    if strategy not in STRATEGIES:
        payload["selection"]["parameters"] = plugin_params
    price_source = window.get("price_source", "native_daily_spread")
    payload["selection"].update({"timeframe": timeframe, "price_source": price_source})
    if liquid is not None:
        payload["provenance"] = {**(payload.get("provenance") or {}), "liquid_window": liquid}
    if metrics_only:
        payload["window"].update({"timeframe": timeframe, "price_source": price_source})
        return payload
    enrich_proof_window_and_notes(payload, account_window, timeframe, price_source)
    return payload


__all__ = [
    "build_1d_catalog",
    "build_h1_catalog",
    "execute_calendar_proof",
]
