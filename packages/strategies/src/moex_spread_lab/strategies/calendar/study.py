from __future__ import annotations

import itertools
from bisect import bisect_right
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from moex_spread_lab.accounting.position_sizing import size_proof
from moex_spread_lab.core.margin import pair_margin
from moex_spread_lab.core.settings import ResearchSettings
from moex_spread_lab.core.universe import CALENDAR_UNIVERSE
from moex_spread_lab.core.w0 import W0Error, run_id

from ..calendar_eval import read_benchmark, row_dict
from ..calendar_ruonia.engine import implied_ruonia_deviation_pp, window_dividend_rub
from .contracts import (
    ASSETS,
    CROSS_EXPIRY_PAIRS,
    EXIT_BUFFER_DAYS,
    FILL_LABELS,
    FX_SOURCE,
    HISTORY_FIELDS,
    HISTORY_FROM,
    MIN_H1_CALENDAR_OBSERVATIONS,
    MONTH_CODES,
    QUARTER_CODES,
    STRATEGIES,
    SYNTHETIC_TRIANGLE_PAIRS,
    ZSCORE_OPTIONS,
    contract_chain,
    fx_factors,
    positive_spread_volume_rows,
    ruonia,
    spread_id,
    terms,
    zscore_options,
)
from .h1_candles import asof_before
from .loaders import cached_till_date, fetch_inputs, offline_loader

_DAILY_ROW_KEYS = "date spread open_spread near_close far_close dev_pp days_to_near_expiry dividend_in_window margin min_volume mult near_price far_price near_open_price far_open_price spread_price spread_open_price spread_last_trade spread_trades near_volume far_volume has_open_quote"
_WINDOW_KEYS = "pair spread_instrument near far first_date last_date near_expiry rows"
_STUDY_WINDOW_KEYS = "pair spread_instrument from to observations"
_SPAN_KEYS = "from to years"
_ASSET_KEYS = "status name tariff_group span windows variants"
_REPORT_KEYS = "schema_version release_state pricing execution volume_rule margin fx dividends benchmark assets"


def _build_daily_window_row(
    d: str,
    day_sources: tuple[dict[str, Any], dict[str, Any], dict[str, Any]],
    terms: dict[str, Any],
    fx_val: float,
    win_ctx: tuple[date, float, float | None, bool],
) -> dict[str, Any]:
    c, e, f = day_sources
    r, n, s, t = win_ctx
    a = float(terms["mult"]) * fx_val
    g, h = float(c["SETTLEPRICE"]), float(e["SETTLEPRICE"])
    i = float(c["OPEN"] or 0)
    j = float(e["OPEN"] or 0)
    b, k = g * a, h * a
    m = k - b
    o = h - g
    p = i > 0 and j > 0
    q = j - i if p else o
    u = q * a if p else m
    return row_dict(
        _DAILY_ROW_KEYS,
        (
            d,
            m,
            u,
            b,
            k,
            implied_ruonia_deviation_pp(m, b, n, s, convergence_supported=t),
            (r - date.fromisoformat(d)).days,
            n > 0,
            pair_margin(b, k),
            float(f["VOLUME"] or 0),
            a,
            g,
            h,
            i,
            j,
            o,
            q,
            f.get("CLOSE"),
            f.get("NUMTRADES"),
            c.get("VOLUME"),
            e.get("VOLUME"),
            p,
        ),
    )


def build_windows(
    histories: dict[str, dict[str, dict[str, Any]]],
    asset: str,
    terms: dict[str, Any],
    ruonia: tuple[list[str], dict[str, float]],
    factors: dict[str, dict[str, float]] | None = None,
) -> list[dict[str, Any]]:
    e = ASSETS[asset]
    n = contract_chain(asset)
    o = max(max(a) for a in histories.values() if a)
    k, p = ruonia
    m = (factors or {}).get(e.get("fx", ""), {})
    q = 12 if e.get("monthly") else 25
    windows: list[dict[str, Any]] = []
    previous_expiry: str | None = None
    r = bool(e.get("convergence"))
    for a, b in itertools.pairwise(n):
        c, h, f = histories.get(a), histories.get(spread_id(a, b)), histories.get(b)
        if not c or not h or not f:
            continue
        d = max(c)
        if d >= o:
            break
        i = date.fromisoformat(d)
        s = (i - timedelta(days=EXIT_BUFFER_DAYS)).isoformat()
        g = [
            d
            for d in sorted(h)
            if (previous_expiry is None or d > previous_expiry)
            and d <= s
            and d in c
            and d in f
            and c[d]["SETTLEPRICE"]
            and f[d]["SETTLEPRICE"]
            and (not e.get("fx") or d in m)
        ]
        previous_expiry = d
        if len(g) < q:
            continue
        t = window_dividend_rub(asset, i)
        j = [
            _build_daily_window_row(
                d,
                (c[d], f[d], h[d]),
                terms,
                m.get(d, 1.0),
                (i, t, asof_before(k, p, d)[1], r),
            )
            for d in g
        ]
        windows.append(
            row_dict(
                _WINDOW_KEYS,
                (
                    f"{a}/{b}",
                    spread_id(a, b),
                    a,
                    b,
                    g[0],
                    g[-1],
                    d,
                    j,
                ),
            )
        )
    return windows


def span_years(windows: list[dict[str, Any]]) -> float:
    return (
        date.fromisoformat(windows[-1]["near_expiry"])
        - date.fromisoformat(windows[0]["first_date"])
    ).days / 365


def _benchmark_mark(dates: list[str], prices: Mapping[str, float], day: str) -> float:
    """Last LQDT mark at or before ``day``; same rule as the proof sizing marks."""
    index = max(0, bisect_right(dates, day) - 1)
    return prices[dates[index]]


@dataclass(frozen=True)
class _SizingContext:
    """Shared inputs of the GUI-rule sizing for one study run."""

    cal: Any
    settings: ResearchSettings
    benchmark: Mapping[str, float]
    dates: list[str]


def _sized_pair_replay(
    ctx: _SizingContext, asset: str, pair: str, strategy: str, fill: str
) -> dict[str, Any] | None:
    """One GUI calendar replay, sized by the GUI rules (capital and 5% entry-bar volume cap)."""
    settings, benchmark, dates = ctx.settings, ctx.benchmark, ctx.dates
    unit = ctx.cal.proof(
        {
            "asset": asset,
            "pair": pair,
            "strategy": strategy,
            "fill": fill,
            "parameters": {},
            "universe": CALENDAR_UNIVERSE,
            "timeframe": "1d",
            "slippage_ticks": settings.slippage_ticks,
        },
        sizing_intents=True,
    )
    if not unit.get("series"):
        return None
    if not dates or dates[0] > unit["series"][0]["date"]:
        raise W0Error("Нет отметки LQDT на начало истории.")
    unit["universe"] = CALENDAR_UNIVERSE
    unit.setdefault(
        "run_id",
        run_id(
            {
                "selection": unit.get("selection", {}),
                "daily": unit["series"],
                "source_hashes": {},
            }
        ),
    )
    marks = {
        r["date"]: _benchmark_mark(dates, benchmark, r.get("benchmark_mark_date") or r["date"][:10])
        for r in unit["series"]
    }
    return size_proof(unit, marks, settings, {})


def _evaluate_asset_study(
    asset: str,
    windows: list[dict[str, Any]],
    cal: Any,
    settings: ResearchSettings,
    benchmark: Mapping[str, float],
) -> dict[str, Any]:
    if not windows:
        return {"status": "no_complete_windows"}
    d = span_years(windows)
    ctx = _SizingContext(cal, settings, benchmark, sorted(benchmark))
    variants: list[dict[str, Any]] = []
    for strategy, fill in itertools.product(STRATEGIES, FILL_LABELS):
        trades: list[dict[str, Any]] = []
        by_window: dict[str, float] = {}
        excess = 0.0
        lqdt = 0.0
        for a in windows:
            sized = _sized_pair_replay(ctx, asset, a["pair"], strategy, fill)
            if sized is None:
                continue
            trades.extend(sized["trades"])
            for t in sized["trades"]:
                by_window[a["pair"]] = by_window.get(a["pair"], 0.0) + t["net_rub"]
            # Excess and LQDT use the same summary definition as the GUI sized replay.
            excess += sized["summary"]["excess_over_lqdt_rub"]
            lqdt += sized["summary"]["lqdt_on_margin_rub"]
        variants.append(
            {
                "strategy": strategy,
                "cost_model": "published_tariff",
                "variant": fill,
                "trades": len(trades),
                "winners": sum(t["net_rub"] > 0 for t in trades),
                "gross_rub": round(sum(t["gross_rub"] for t in trades), 2),
                "costs_rub": round(sum(t["costs_rub"] for t in trades), 2),
                "net_rub": round(sum(t["net_rub"] for t in trades), 2),
                "lqdt_on_pair_margin_while_open_rub": round(lqdt, 2),
                "excess_over_lqdt_on_margin_rub": round(excess, 2),
                "windows_with_trades": len(by_window),
                "windows_net_positive": sum(v > 0 for v in by_window.values()),
                "excess_pp_per_year_on_allocation": round(
                    excess / settings.initial_capital_rub / d * 100,
                    3,
                ),
            }
        )
    return row_dict(
        _ASSET_KEYS,
        (
            "evaluated",
            ASSETS[asset]["name"],
            ASSETS[asset]["group"],
            row_dict(
                _SPAN_KEYS, (windows[0]["first_date"], windows[-1]["near_expiry"], round(d, 2))
            ),
            [
                row_dict(
                    _STUDY_WINDOW_KEYS,
                    (
                        a["pair"],
                        a["spread_instrument"],
                        a["first_date"],
                        a["last_date"],
                        len(a["rows"]),
                    ),
                )
                for a in windows
            ],
            variants,
        ),
    )


def run_calendar_study(
    cache_dir: Path,
    benchmark_path: Path,
    benchmark_cache_dir: Path,
    contracts_path: Path,
    **options: Any,
) -> dict[str, Any]:
    a = options.get("assets", tuple(ASSETS))
    till_date: str = options["till_date"]
    fetch_fn: Any = options.get("fetch_fn", fetch_inputs)
    cal: Any = options["calendar"]
    settings: ResearchSettings = options["settings"]
    histories = fetch_fn(cache_dir, a, till_date)
    benchmark = read_benchmark(benchmark_path)
    c = ruonia(benchmark_cache_dir / "CBR_RUONIA.json")
    b = terms(contracts_path, a)
    factors = fx_factors(histories)
    d = {
        asset: _evaluate_asset_study(
            asset,
            build_windows(histories, asset, b[asset], c, factors) if asset in b else [],
            cal,
            settings,
            benchmark,
        )
        for asset in a
    }
    return row_dict(
        _REPORT_KEYS,
        (
            "calendar-spread-study.v4",
            "exploratory_inconclusive",
            "spread = far leg settlement minus near leg settlement (identical to the exchange spread settlement where published); opens are leg opens",
            "native spread order: tariff on both legs, slippage once per side; next_open is the primary fill",
            "sizing: the GUI calendar replay sized per window by size_proof (initial capital, max-affordable contracts, 5% of the entry-bar reference volume); one study row per strategy and fill",
            "no whole-window volume pre-screen; positive-volume observations feed strategy analysis and per-session execution rules remain separate",
            "current margin-to-notional ratio of the live contract applied to historical settlements (fallback, A-05)",
            "USD- and CNY-quoted point values are rescaled by the front Si or CR settlement relative to today (approximation)",
            "SBER ex-dates from a third-party seed database, unverified; none for other stocks (convergence runs only for SR and GZ)",
            "LQDT lineage; excess subtracts LQDT return on pair margin while a position is open",
            d,
        ),
    )


__all__ = [
    "ASSETS",
    "CROSS_EXPIRY_PAIRS",
    "EXIT_BUFFER_DAYS",
    "FILL_LABELS",
    "FX_SOURCE",
    "HISTORY_FIELDS",
    "HISTORY_FROM",
    "MIN_H1_CALENDAR_OBSERVATIONS",
    "MONTH_CODES",
    "QUARTER_CODES",
    "STRATEGIES",
    "SYNTHETIC_TRIANGLE_PAIRS",
    "ZSCORE_OPTIONS",
    "build_windows",
    "cached_till_date",
    "contract_chain",
    "fetch_inputs",
    "fx_factors",
    "offline_loader",
    "positive_spread_volume_rows",
    "run_calendar_study",
    "ruonia",
    "spread_id",
    "terms",
    "zscore_options",
]
