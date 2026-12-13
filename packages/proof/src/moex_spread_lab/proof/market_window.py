"""Shared market window for pair proofs: one cut-off, no strategy decisions.

Built-in strategies and drop-in plugins read the same cut price series, funding
evidence, liquidity metadata and multipliers from here. Nothing in this module
evaluates a strategy, so building a chart template never needs a replay.
"""

from __future__ import annotations

from array import array
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, cast

from moex_spread_lab.core.margin import contracts_margin
from moex_spread_lab.core.timeframes import get_timeframe
from moex_spread_lab.strategies.pair_mean_reversion.engine import compute_rolling_z
from moex_spread_lab.strategies.pair_screener import _session_volumes

from .liquid_window import starts_at_L
from .payload_tools import UNIT_QUANTITY, has_positive_leg_observations


@dataclass(frozen=True, slots=True)
class ReplaySpec:
    """One request-scoped pair replay (price or carry settlement) bound to prepared inputs."""

    inputs: Any
    pair: dict[str, Any]
    execution: dict[str, Any]
    params: dict[str, Any]
    terms: dict[str, dict[str, Any]]
    prepared: tuple[Any, ...]
    through: str | None = None
    cache: dict[str, Any] | None = None
    benchmark_dates: list[str] | None = None
    benchmark_prices: dict[str, float] | None = None
    # Liquid sub-period plan over the prepared rows; None means the full history.
    liquid: Any = None


@dataclass(frozen=True, slots=True)
class PairMarketWindow:
    """Cut-off price series, funding evidence and derived multipliers for one replay."""

    spec: ReplaySpec
    series: dict[str, Any]
    analysis_rows: list[dict[str, Any]]
    spread_ticks: array[float]
    # Spread ticks of every analysis bar up to the cut-off, before the liquid start L.
    # The chart z-score is computed over these so it has the same warmup as the plugin.
    warmup_spread_ticks: array[float]
    evidence: Any
    marks: dict[str, Any]
    funding_swaprates: dict[str, Any]
    volume_map: dict[str, dict[str, Any]]
    funding_window: Any
    near_mult: float
    far_mult: float
    margin_pair: float


def cached(cache: dict[Any, Any] | None, key: Any, build: Callable[[], Any]) -> Any:
    """Memoise a per-request derivation; a `None` cache means "no caching for this run"."""
    if cache is None:
        return build()
    if key not in cache:
        cache[key] = build()
    return cache[key]


def _inside_cutoff(row: dict[str, Any], through: str, intraday: bool) -> bool:
    intraday_day = len(through) == 10 and intraday
    key = row.get("session_date", row["date"][:10]) if intraday_day else row["date"]
    return key <= through


def _cap_cutoff(through: str | None, last: str) -> str:
    """The earlier of a request cut-off and R, at the precision of each.

    A date-only value means the whole session; a timestamp is exact. When both fall on
    the same session, the timestamp is the tighter bound. Mixed precision is never
    compared as plain strings, because `2026-06-10T12:00:00` sorts after `2026-06-10`.
    """
    if through is None:
        return last
    if len(through) == 10 and len(last) > 10:
        return last if through >= last[:10] else through
    if len(through) > 10 and len(last) == 10:
        return through if through[:10] <= last else last
    return min(through, last)


def effective_through(spec: ReplaySpec) -> str | None:
    """Replay cut-off: the request's `through`, never later than the liquid R.

    Same-timeframe plans cut at R's bar timestamp; other plans at R's session.
    """
    if spec.liquid is None:
        return spec.through
    plan = spec.liquid
    last = plan.last_key if plan.exact else plan.period.last_session
    return _cap_cutoff(spec.through, last)


def _base_window(spec: ReplaySpec) -> tuple[Any, ...]:
    """Cut the prepared series at `through` and derive the cut-specific primitives.

    With a liquid plan the account and every report start at L and end at R. The
    rows before L are kept only as warmup in the plugin window (see `_snapshot`).
    """
    series, analysis_rows, window = spec.prepared[0], spec.prepared[1], spec.prepared[2]
    intraday = get_timeframe(series["timeframe"]).intraday
    liquid = spec.liquid
    through = effective_through(spec)
    evidence = window.resolve(through) if window is not None else None
    if through is not None:
        series = {
            **series,
            "rows": [row for row in series["rows"] if _inside_cutoff(row, through, intraday)],
        }
        analysis_rows = [row for row in analysis_rows if _inside_cutoff(row, through, intraday)]
    full_ticks = array("d", (float(item["spread_ticks"]) for item in analysis_rows))
    if liquid is not None:
        series = {
            **series,
            "rows": [row for row in series["rows"] if starts_at_L(row, liquid)],
        }
        analysis_rows = [row for row in analysis_rows if starts_at_L(row, liquid)]
    return (
        series,
        analysis_rows,
        array("d", (float(item["spread_ticks"]) for item in analysis_rows)),
        full_ticks,
        evidence,
        evidence.marks if evidence else {},
        evidence.rates if evidence else {},
        {row["date"]: row for row in series["rows"]},
    )


def resolve_window(spec: ReplaySpec) -> PairMarketWindow:
    """Apply the cut-off and derive everything the replay reuses across parameters."""
    through_cache = spec.cache["through"] if spec.cache is not None else None
    liquid_key = None if spec.liquid is None else (spec.liquid.first_index, spec.liquid.last_index)
    base = cached(through_cache, (spec.through, liquid_key), lambda: _base_window(spec))
    series, analysis_rows, ticks, full_ticks, evidence, marks, rates, volume_map = base
    near, far = spec.pair["near"], spec.pair["far"]
    near_contract, far_contract = series["contracts"][near], series["contracts"][far]
    return PairMarketWindow(
        spec=spec,
        series=series,
        analysis_rows=analysis_rows,
        spread_ticks=ticks,
        warmup_spread_ticks=full_ticks,
        evidence=evidence,
        marks=marks,
        funding_swaprates=rates,
        volume_map=volume_map,
        funding_window=spec.prepared[2],
        near_mult=float(near_contract["tick_value"]) / float(near_contract["tick_size"]),
        far_mult=float(far_contract["tick_value"]) / float(far_contract["tick_size"]),
        margin_pair=contracts_margin(
            near_contract,
            far_contract,
            series["rows"][0]["near_close"],
            series["rows"][0]["far_close"],
            UNIT_QUANTITY,
        ),
    )


def sessions_for(window: PairMarketWindow) -> dict[str, Any]:
    """Per-session volumes of both legs, cached for the whole request."""
    spec = window.spec
    near, far = spec.pair["near"], spec.pair["far"]

    def build() -> dict[str, Any]:
        return _session_volumes(spec.inputs, spec.pair, window.series["timeframe"]) or {
            near: {},
            far: {},
        }

    if spec.cache is None:
        return build()
    if "sessions" not in spec.cache:
        spec.cache["sessions"] = build()
    return spec.cache["sessions"]


def _has_volume_observations(window: PairMarketWindow) -> bool:
    sessions = sessions_for(window)
    near, far = window.spec.pair["near"], window.spec.pair["far"]
    near_volumes, far_volumes = sessions.get(near, {}), sessions.get(far, {})

    def leg_volumes(row: dict[str, Any]) -> tuple[Any, Any]:
        key = row.get("timestamp", row["date"])
        return near_volumes.get(key), far_volumes.get(key)

    return has_positive_leg_observations(leg_volumes(row) for row in window.series["rows"])


def window_meta(window: PairMarketWindow) -> dict[str, Any]:
    """Required paired observation evidence for the current cut-off, without extrema."""
    cache = window.spec.cache
    observed = cached(
        cache.setdefault("meta", {}) if cache is not None else None,
        window.spec.through,
        lambda: _has_volume_observations(window),
    )
    return {
        "has_volume_observations": observed,
    }


def chart_signal_z(window: PairMarketWindow, lookback: int, delay: int) -> dict[str, float | None]:
    """Indicator column for the chart: the delayed rolling z of each analysis bar.

    The z-score runs over every bar up to the cut-off, warmup before L included, exactly
    as the plugin computes it. Only the bars from L on are reported.
    """
    cache = window.spec.cache
    # The warmup series depends on the cut-off only, so the cache key needs no liquid part.
    z_scores = cached(
        cache["z"] if cache is not None else None,
        (window.spec.through, lookback, delay),
        # The kernel reads any float buffer; the typed array avoids a per-trial list copy.
        lambda: compute_rolling_z(
            cast("list[float]", window.warmup_spread_ticks),
            lookback=lookback,
            decision_delay_bars=delay,
        ),
    )
    # Analysis rows are a suffix of the warmup series (both end at the cut-off).
    offset = len(window.warmup_spread_ticks) - len(window.analysis_rows)
    return {
        row["date"]: round(float(z_scores[index + offset]), 8)
        if index + offset - delay >= lookback and z_scores[index + offset] is not None
        else None
        for index, row in enumerate(window.analysis_rows)
    }
