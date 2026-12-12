"""Published MOEX derivatives taker tariff, dated VTB broker fee, slippage, and LQDT overlay.

Broker fee unit: RUB per contract per side. `broker_fee_schedule` lists evidenced,
non-overlapping date segments (A-09, #472): VTB Appendix 9 (2026-07-31), item 3.2,
charges 0 RUB through 2026-12-31 and RUB 1 per contract from 2027-01-01. A trade
date outside every segment is unevidenced, so pricing fails closed instead of
charging zero.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import date
from itertools import pairwise
from types import MappingProxyType
from typing import Any, NamedTuple, cast

from moex_spread_lab.core.constants import (
    DEFAULT_SLIPPAGE_TICKS,
    MAX_SLIPPAGE_TICKS,
    TAKER_RATE_COMMODITY,
    TAKER_RATE_CURRENCY,
    TAKER_RATE_DIGITAL,
    TAKER_RATE_INDEX,
    TAKER_RATE_INTEREST,
    TAKER_RATE_PERCENT_DENOMINATOR,
    TAKER_RATE_PERPETUAL_STOCK,
    TAKER_RATE_STOCK,
    VTB_DERIVATIVES_FEE_FROM,
    VTB_DERIVATIVES_FEE_RUB,
    VTB_DERIVATIVES_ZERO_FEE_TILL,
)
from moex_spread_lab.core.universe import CONTRACT_GROUP
from moex_spread_lab.core.w0 import W0Error

COST_SCHEMA = "cost-profile.v3"
COST_COMPONENTS = ("exchange_clearing", "broker", "slippage")
# RUB: cash below this is float noise from the daily walk, not an unfunded account.
SHORTFALL_TOLERANCE = 1e-7
TARIFF_SOURCE = (
    "https://www.moex.com/s93 (fetched 2026-11-08); docs/inputs/professionalny.pdf; "
    "docs/inputs/vtb_appendix9_2026-07-31.pdf (item 3.2)"
)
TAKER_RATE_PERCENT = {
    "currency": TAKER_RATE_CURRENCY,
    "interest": TAKER_RATE_INTEREST,
    "stock": TAKER_RATE_STOCK,
    "index": TAKER_RATE_INDEX,
    "commodity": TAKER_RATE_COMMODITY,
    "perpetual_stock": TAKER_RATE_PERPETUAL_STOCK,
    "digital": TAKER_RATE_DIGITAL,
}
_EXPIRY_CODE = re.compile(r"[FGHJKMNQUVXZ]\d{1,2}$")


_PROFILE_KEYS = (
    "schema_version",
    "scenario",
    "status",
    "slippage_ticks",
    "broker_fee_unit",
    "broker_fee_schedule",
    "taker_rate_percent",
    "source",
)


@dataclass(frozen=True, slots=True)
class CompiledTariffProfile(Mapping[str, Any]):
    """Immutable validated tariff inputs with a read-only legacy mapping view."""

    slippage_ticks: float
    taker_rates: Mapping[str, float]
    fee_segments: tuple[tuple[date | None, date | None, float], ...]
    _schedule_view: tuple[tuple[str | None, str | None, int | float], ...]
    schema_version: str = COST_SCHEMA
    scenario: str = "moex_taker_tariff_vtb_broker_schedule"
    status: str = "published_tariff_group_assignment_partly_assumed"
    broker_fee_unit: str = "rub_per_contract_per_side"
    source: str = TARIFF_SOURCE

    def __post_init__(self) -> None:
        object.__setattr__(self, "taker_rates", MappingProxyType(dict(self.taker_rates)))
        object.__setattr__(
            self,
            "fee_segments",
            tuple((start, till, fee) for start, till, fee in self.fee_segments),
        )
        object.__setattr__(
            self,
            "_schedule_view",
            tuple((start, till, fee) for start, till, fee in self._schedule_view),
        )

    def __getitem__(self, key: str) -> Any:
        if key == "taker_rate_percent":
            return dict(self.taker_rates)
        if key == "broker_fee_schedule":
            return [
                {"from": start, "till": till, "rub_per_contract_per_side": fee}
                for start, till, fee in self._schedule_view
            ]
        if key in (
            "schema_version",
            "scenario",
            "status",
            "slippage_ticks",
            "broker_fee_unit",
            "source",
        ):
            return getattr(self, key)
        raise KeyError(key)

    def __iter__(self) -> Iterator[str]:
        return iter(_PROFILE_KEYS)

    def __len__(self) -> int:
        return len(_PROFILE_KEYS)

    def __deepcopy__(self, memo: dict[int, Any]) -> CompiledTariffProfile:
        memo[id(self)] = self
        return self


def tariff_group(secid: str) -> str | None:
    """Tariff group of a futures secid (`SiH7`) or perpetual (`SBERF`); None fails closed."""
    expiry = _EXPIRY_CODE.search(secid)
    # A dated contract carries exactly one expiry suffix. A code that still ends
    # in expiry characters after one strip (MXH7Z6) is malformed data, not a new
    # base code: it must fail closed, never classify through a second strip.
    base = secid[: expiry.start()] if expiry is not None else secid
    return CONTRACT_GROUP.get(base)


def default_broker_fee_schedule() -> list[dict[str, Any]]:
    """Evidenced VTB derivatives broker fee for individual clients (A-09, #472)."""
    return [
        {"from": None, "till": VTB_DERIVATIVES_ZERO_FEE_TILL, "rub_per_contract_per_side": 0.0},
        {
            "from": VTB_DERIVATIVES_FEE_FROM,
            "till": None,
            "rub_per_contract_per_side": VTB_DERIVATIVES_FEE_RUB,
        },
    ]


def _iso_or_none(value: object) -> date | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise W0Error("broker fee window must be an ISO date")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise W0Error("broker fee window must be an ISO date") from exc


def _finite_number(
    value: object,
    message: str,
    *,
    minimum: float | None = None,
    maximum: float | None = None,
    strict_minimum: bool = False,
) -> float:
    if (
        not isinstance(value, (int, float))
        or isinstance(value, bool)
        or not math.isfinite(value)
        or (minimum is not None and (value <= minimum if strict_minimum else value < minimum))
        or (maximum is not None and value > maximum)
    ):
        raise W0Error(message)
    return float(value)


def _fee_amount(value: object) -> float:
    return _finite_number(
        value, "broker fee must be a finite non-negative RUB amount per contract", minimum=0.0
    )


def _fee_segments(raw: object) -> tuple[tuple[date | None, date | None, float], ...]:
    """Validated `(from, till, fee)` segments in date order; they must not overlap."""
    if not isinstance(raw, list) or not raw:
        raise W0Error("cost profile is missing the broker fee schedule")
    segments: list[tuple[date | None, date | None, float]] = []
    for item in cast(list[object], raw):
        if not isinstance(item, dict):
            raise W0Error("broker fee schedule entries must be mappings")
        entry = cast(dict[str, Any], item)
        start, till = _iso_or_none(entry.get("from")), _iso_or_none(entry.get("till"))
        if start is not None and till is not None and start > till:
            raise W0Error("broker fee window must not end before it starts")
        segments.append((start, till, _fee_amount(entry.get("rub_per_contract_per_side"))))
    for (_, prev_till, _), (start, _, _) in pairwise(segments):
        if prev_till is None or start is None or start <= prev_till:
            raise W0Error("broker fee schedule segments must be ordered and must not overlap")
    return tuple(segments)


def tariff_profile(
    slippage_ticks: object = DEFAULT_SLIPPAGE_TICKS,
    *,
    broker_fee: object = None,
    broker_fee_effective_to: object = None,
) -> CompiledTariffProfile:
    """Default: the evidenced VTB schedule. An explicit fee/window gives one closed segment."""
    slippage = _finite_number(
        slippage_ticks,
        "slippage must be 0–10 ticks per leg and side",
        minimum=0.0,
        maximum=MAX_SLIPPAGE_TICKS,
    )
    schedule = default_broker_fee_schedule()
    if broker_fee is not None or broker_fee_effective_to is not None:
        till = (
            VTB_DERIVATIVES_ZERO_FEE_TILL
            if broker_fee_effective_to is None
            else broker_fee_effective_to
        )
        fee = 0.0 if broker_fee is None else broker_fee
        schedule = [{"from": None, "till": till, "rub_per_contract_per_side": fee}]
    fee_segments = _fee_segments(schedule)
    rates = MappingProxyType(_taker_rates({"taker_rate_percent": TAKER_RATE_PERCENT}))
    schedule_view = tuple(
        (
            cast(str | None, entry.get("from")),
            cast(str | None, entry.get("till")),
            cast(int | float, entry["rub_per_contract_per_side"]),
        )
        for entry in schedule
    )
    return CompiledTariffProfile(
        slippage_ticks=slippage,
        taker_rates=rates,
        fee_segments=fee_segments,
        _schedule_view=schedule_view,
    )


def _taker_rates(profile: Mapping[str, Any]) -> dict[str, float]:
    raw = profile.get("taker_rate_percent")
    if not isinstance(raw, dict) or not raw:
        raise W0Error("cost profile is missing taker_rate_percent")
    rates: dict[str, float] = {}
    for group, rate in cast(dict[str, Any], raw).items():
        rates[str(group)] = _finite_number(
            rate, f"taker rate for {group} must be a finite non-negative percent", minimum=0.0
        )
    return rates


def _broker_fee(segments: tuple[tuple[date | None, date | None, float], ...], as_of: date) -> float:
    for start, till, fee in segments:
        if (start is None or start <= as_of) and (till is None or as_of <= till):
            return fee
    covered = ", ".join(f"{start or '…'}–{till or '…'}" for start, till, _ in segments)
    # User-facing (#472): shown verbatim as the window/proof reason in UI and CLI.
    raise W0Error(
        f"Комиссия брокера ВТБ на срочном рынке подтверждена только для периодов {covered} "
        f"(A-09), а сделка датирована {as_of.isoformat()}. Расчёт не подставляет нулевую "
        "комиссию: нужен подтверждённый тариф на эту дату (broker_fee_schedule)."
    )


def _leg_values(contract: object, price: object) -> tuple[str, float, float, float]:
    if not isinstance(contract, dict):
        raise W0Error("side cost leg must be a contract mapping")
    leg = cast(dict[str, Any], contract)
    secid = leg.get("secid")
    if not isinstance(secid, str) or not secid:
        raise W0Error("side cost leg is missing its secid")
    tick_value = _positive(leg.get("tick_value"), f"{secid} tick value")
    tick_size = _positive(leg.get("tick_size"), f"{secid} tick size")
    return secid, tick_value, tick_size, _positive(price, f"{secid} price")


def _quantity(value: object) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        raise W0Error("quantity must be a positive integer number of contracts")
    return value


def _positive(value: object, name: str) -> float:
    return _finite_number(
        value, f"{name} must be a finite positive number", minimum=0.0, strict_minimum=True
    )


def side_cost(
    profile: Mapping[str, Any],
    legs: list[tuple[dict[str, Any], float]],
    quantity: int,
    *,
    as_of: str,
    native_spread: bool = False,
) -> dict[str, float]:
    """Native calendar-spread orders pay tariff on both legs but cross one spread book for slippage."""
    quantity = _quantity(quantity)
    if not legs:
        raise W0Error("side cost needs at least one leg")
    try:
        trade_date = date.fromisoformat(str(as_of)[:10])
    except ValueError as exc:
        raise W0Error("side cost requires an ISO trade date") from exc
    if isinstance(profile, CompiledTariffProfile):
        rates = profile.taker_rates
        broker_fee = _broker_fee(profile.fee_segments, trade_date)
        slippage_ticks = profile.slippage_ticks
    else:
        rates = _taker_rates(profile)
        segments = _fee_segments(profile.get("broker_fee_schedule"))
        broker_fee = _broker_fee(segments, trade_date)
        slippage_ticks = _finite_number(
            profile.get("slippage_ticks"),
            "slippage ticks must be a finite non-negative number",
            minimum=0.0,
        )
    exchange = slippage = 0.0
    for position, (contract, price) in enumerate(legs):
        secid, tick_value, tick_size, leg_price = _leg_values(contract, price)
        group = contract.get("tariff_group") or tariff_group(secid)
        if group is None:
            raise W0Error(f"no tariff group assigned for {secid}")
        if group not in rates:
            raise W0Error(f"cost profile has no taker rate for {group}")
        exchange += (
            leg_price
            * tick_value
            / tick_size
            * rates[group]
            / TAKER_RATE_PERCENT_DENOMINATOR
            * quantity
        )
        if not native_spread or position == 0:
            slippage += slippage_ticks * tick_value * quantity
    return {
        "exchange_clearing": exchange,
        "broker": broker_fee * quantity * len(legs),
        "slippage": slippage,
    }


def _add_side_costs(totals: dict[str, float], leg: object) -> None:
    if leg is None:
        return
    raw: object = (cast(dict[str, Any], leg).get("costs") or {}) if isinstance(leg, dict) else None
    if not isinstance(raw, dict):
        raise W0Error("trade side must be a cost block")
    for key, value in cast(dict[str, Any], raw).items():
        if key not in totals:
            raise W0Error(f"unknown cost component {key}")
        totals[key] += _finite_number(value, f"cost component {key} must be a finite RUB amount")


def cost_totals(trades: list[dict[str, Any]]) -> dict[str, float]:
    """Published breakdown; it must add up to the per-trade `costs_rub` the ledger uses."""
    totals: dict[str, float] = dict.fromkeys(COST_COMPONENTS, 0.0)
    for trade in trades:
        for side in ("entry", "exit"):
            _add_side_costs(totals, trade.get(side))
    return {key: round(value, 2) for key, value in totals.items()}


class LqdtOverlay(NamedTuple):
    """Daily free-cash walk with shortfall diagnostics for fixed-size overlays."""

    values: list[float]
    shortfall_rows: int
    first_shortfall_index: int | None
    max_deficit: float
    free_values: tuple[float, ...] = ()


def _overlay_series(
    name: str, series: object, *, minimum: float | None = None, strict: bool = False
) -> list[float]:
    if not isinstance(series, list) or not series:
        raise W0Error(f"LQDT overlay {name} cannot be empty")
    values: list[float] = []
    for value in cast(list[Any], series):
        number = _finite_number(value, f"LQDT overlay {name} must be finite numbers")
        if minimum is not None and (number <= minimum if strict else number < minimum):
            raise W0Error(f"LQDT overlay {name} must be {'>' if strict else '>='} {minimum}")
        values.append(number)
    return values


def _overlay_inputs(
    capital: object,
    cumulative_pnl: object,
    margins: object,
    benchmark_prices: object,
) -> tuple[float, list[float], list[float], list[float]]:
    capital = _finite_number(
        capital,
        "LQDT overlay capital must be a finite positive RUB amount",
        minimum=0.0,
        strict_minimum=True,
    )
    pnl = _overlay_series("cumulative pnl", cumulative_pnl)
    held = _overlay_series("margins", margins, minimum=0.0)
    prices = _overlay_series("benchmark prices", benchmark_prices, minimum=0.0, strict=True)
    if not len(pnl) == len(held) == len(prices):
        raise W0Error("LQDT overlay series must align row by row")
    return capital, pnl, held, prices


def lqdt_overlay_values(
    capital: float,
    cumulative_pnl: list[float],
    margins: list[float],
    benchmark_prices: list[float],
) -> LqdtOverlay:
    """Free cash compounds with LQDT; reserved margin stays idle in cash (A-11).

    A negative free balance is an unfunded account, not LQDT-financed credit: it
    earns no benchmark return and is reported as a deficit so the caller can
    reject the run instead of letting the shortfall compound like a loan.
    """
    free, cumulative_pnl, margins, benchmark_prices = _overlay_inputs(
        capital, cumulative_pnl, margins, benchmark_prices
    )
    values: list[float] = []
    free_values: list[float] = []
    shortfall_rows = 0
    first_shortfall_index: int | None = None
    max_deficit = 0.0
    for index, pnl in enumerate(cumulative_pnl):
        growth = benchmark_prices[index] / benchmark_prices[index - 1] if index else 1.0
        previous_pnl = cumulative_pnl[index - 1] if index else 0.0
        previous_margin = margins[index - 1] if index else 0.0
        if free > 0:
            free *= growth
        free += (pnl - previous_pnl) - (margins[index] - previous_margin)
        if free < -SHORTFALL_TOLERANCE:
            shortfall_rows += 1
            if first_shortfall_index is None:
                first_shortfall_index = index
            max_deficit = max(max_deficit, -free)
        free_values.append(free)
        values.append(free + margins[index])
    return LqdtOverlay(
        values, shortfall_rows, first_shortfall_index, max_deficit, tuple(free_values)
    )
