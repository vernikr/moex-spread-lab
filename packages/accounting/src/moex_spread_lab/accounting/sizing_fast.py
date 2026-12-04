"""Validated fill terms and the columnar C99 metrics-only sizing engine."""

from __future__ import annotations

import math
from array import array
from copy import deepcopy
from typing import Any, cast

from moex_spread_lab.core.constants import (
    ALLOCATION_EPSILON,
    SIZING_QUANTITY_CEILING,
)
from moex_spread_lab.core.margin import contracts_margin, pair_margin
from moex_spread_lab.core.w0 import W0Error

from .costs import TAKER_RATE_PERCENT, side_cost, tariff_profile
from .exit_execution import add_costs, scaled_costs
from .volume_cap import reference_volume_and_source, volume_cap_quantity

_COST_KEYS = ("exchange_clearing", "broker", "slippage")


type AcceptedTrade = tuple[
    int,
    int,
    float,
    float,
    float,
    float,
    float,
    float,
    float,
    float,
    float,
    int,
    int,
    int,
]

type ScalarAcceptedTrade = tuple[int, int, float]

type ScanColumns = tuple[
    list[str],
    array[float],
    array[float],
    array[float],
    array[float],
    array[int],
    array[int],
    array[int],
    array[int],
    array[float],
    array[float],
    array[float],
    array[float],
    array[float],
    dict[str, int],
]


def positive(value: Any, name: str) -> float:
    if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
        raise W0Error(f"Нет пригодного значения для расчёта размера: {name}.")
    return float(value)


def carry_settlement(proof: dict[str, Any]) -> bool:
    return (
        proof["selection"]["strategy"] == "funding_only"
        or proof.get("accounting_policy") == "carry_settlement.v1"
    )


def _validate_costs(costs: dict[str, float]) -> None:
    if any(not math.isfinite(v) or v < 0 for v in costs.values()):
        raise W0Error("Неизвестные издержки не могут стать нулём при расчёте размера.")


def maximum_quantity(
    budget: float,
    margin: float,
    unit_costs: dict[str, float],
) -> int:
    """Largest integer paying margin, entry and an entry-priced exit-cost reserve."""
    margin = positive(margin, "ГО пары")
    if not math.isfinite(budget) or budget <= 0:
        return 0
    _validate_costs(unit_costs)

    def requirement(qty: int) -> float:
        costs = 0.0
        for value in unit_costs.values():
            costs += round(value * qty, 2)
        return margin * qty + 2 * costs

    # Requirement is non-decreasing in quantity, so the exact boundary is found by bisection
    # inside a bound that an extreme budget-to-margin ratio cannot blow up.
    ratio = budget / margin
    cap = (
        SIZING_QUANTITY_CEILING
        if not math.isfinite(ratio)
        else min(math.floor(ratio) + 2, SIZING_QUANTITY_CEILING)
    )
    low = 0
    while low < cap:
        mid = low + (cap - low + 1) // 2
        if requirement(mid) <= budget + ALLOCATION_EPSILON:
            low = mid
        else:
            cap = mid - 1
    return low


def _trade_margin_hurdle(trade: dict[str, Any], marks: dict[str, float]) -> float:
    entry_day = trade["entry"]["date"]
    entry_mark = marks[entry_day]
    fills = trade.get("exit_fills")
    if not isinstance(fills, list) or not fills:
        return trade["margin_rub"] * (marks[trade["exit"]["date"]] / entry_mark - 1)
    quantity = int(trade["quantity"])
    unit_margin = trade["margin_rub"] / quantity
    return sum(
        unit_margin * int(fill["quantity"]) * (marks[fill["date"]] / entry_mark - 1)
        for fill in fills
    )


def hydrate_trade(
    trade: dict[str, Any],
    marks: dict[str, float],
    costs: float | None = None,
    *,
    funding: float | None = None,
    native: bool = False,
    lqdt_hurdle: float | None = None,
) -> None:
    if costs is None:
        costs = sum(sum(trade[side]["costs"].values()) for side in ("entry", "exit"))
    trade["costs_rub"] = round(costs, 2)
    trade["net_rub"] = round(trade["gross_rub"] - trade["costs_rub"], 2)
    hurdle = _trade_margin_hurdle(trade, marks) if lqdt_hurdle is None else lqdt_hurdle
    trade["lqdt_on_margin_rub"] = round(hurdle, 2)
    if funding is None:
        return
    if trade.get("funding_rub") is not None or not native:
        trade["funding_rub"] = funding
    trade["excess_rub"] = round(trade["net_rub"] - trade["lqdt_on_margin_rub"], 2)
    trade["result"] = "win" if trade["net_rub"] > 0 else "loss" if trade["net_rub"] < 0 else "flat"
    if "gross_rub_static" in trade and not trade.pop("_gross_static_scaled", False):
        trade["gross_rub_static"] = round(trade["gross_rub_static"] * trade["quantity"], 2)


class Terms:
    def __init__(self, proof: dict[str, Any], contracts: dict[str, Any], settings: Any) -> None:
        self.settings = settings
        self.native = proof.get("universe") == "calendar_native"
        self.native_order = (
            self.native and proof["selection"].get("price_source") != "synthetic_leg_proxy"
        )
        self.rows: list[dict[str, Any]] = proof["series"]
        self.open_fill = proof["selection"].get("fill") == "next_open"
        self.profile = tariff_profile(settings.slippage_ticks)
        contract = proof["contract"]
        self.legs: list[dict[str, Any]] = []
        self.margin = 0.0
        if self.native:
            self.tick_size = positive(contract.get("tick_size"), "шаг цены")
            self.reference_point = positive(contract.get("point_value_rub"), "стоимость пункта")
            self.group = self._tariff_group(contract)
        else:
            instrument = proof["instrument"]
            try:
                self.legs = [contracts[instrument[k]] for k in ("near", "far")]
            except KeyError as exc:
                raise W0Error("Нет параметров обеих ног для расчёта размера.") from exc
            for leg in self.legs:
                positive(leg.get("tick_size"), "шаг цены ноги")
                positive(leg.get("tick_value"), "стоимость шага ноги")

    def _tariff_group(self, contract: dict[str, Any]) -> str:
        group = contract.get("tariff_group")
        if not isinstance(group, str) or group not in TAKER_RATE_PERCENT:
            raise W0Error(f"Нет тарифной группы у контракта для расчёта размера: {group!r}.")
        return group

    def point(self, index: int) -> float:
        return (
            positive(self.rows[index].get("point_value_rub"), "дневная стоимость пункта")
            if self.native
            else 1.0
        )

    def fill_point(self, index: int, *, at_open: bool) -> float:
        if self.native and at_open:
            return self.point(index - 1) if index else self.reference_point
        return self.point(index)

    def execution_fill(self, index: int, *, at_open: bool) -> dict[str, Any]:
        """Observed fill proxy for a delayed partial exit on ``index``."""
        row = self.rows[index]
        suffix = "_open" if at_open else ""
        near = row[f"near{suffix}"]
        far = row[f"far{suffix}"]
        spread = row.get(f"spread{suffix}")
        far_value = far
        if spread is None and not self.native:
            near_point = float(self.legs[0]["tick_value"]) / float(self.legs[0]["tick_size"])
            far_point = float(self.legs[1]["tick_value"]) / float(self.legs[1]["tick_size"])
            spread = round(near * near_point - far * far_point, 8)
            far_value = far * far_point
        elif spread is None:
            spread = round(near - far, 8)
        spread_rel = row.get(f"spread{suffix}_rel")
        if spread_rel is None and far_value:
            spread_rel = round(spread / far_value * 100.0, 6)
        return {
            "date": row["date"],
            "benchmark_mark_date": row.get("benchmark_mark_date"),
            "near_price": near,
            "far_price": far,
            "spread_fill": spread,
            "spread_fill_rel": spread_rel,
            "near_volume": row.get("near_volume", row.get("volume")),
            "far_volume": row.get("far_volume"),
            "spread_volume": row.get("spread_volume"),
            "margin_rub": None,
            "costs": {},
        }

    def at_fill(
        self, fill: dict[str, Any], index: int, *, at_open: bool
    ) -> tuple[float, dict[str, float]]:
        near = positive(fill.get("near_price"), "near_price")
        far = positive(fill.get("far_price"), "far_price")
        point = self.fill_point(index, at_open=at_open)
        if self.native:
            common = {
                "tick_size": self.tick_size,
                "tick_value": point * self.tick_size,
                "tariff_group": self.group,
            }
            legs = [({**common, "secid": "near"}, near), ({**common, "secid": "far"}, far)]
            margin = pair_margin(near * point, far * point)
        else:
            legs = list(zip(self.legs, (near, far), strict=True))
            margin = contracts_margin(self.legs[0], self.legs[1], near, far)
        return margin, side_cost(
            self.profile,
            legs,
            1,
            as_of=str(self.rows[index]["date"]),
            native_spread=self.native_order,
        )

    def posted_margin(self, index: int, quantity: int) -> float:
        row = self.rows[index]
        if self.native:
            return (
                pair_margin(row["near"] * self.point(index), row["far"] * self.point(index))
                * quantity
            )
        return contracts_margin(self.legs[0], self.legs[1], row["near"], row["far"]) * quantity


def _scan_terms_shape(terms: Terms) -> tuple[Any, ...]:
    return (
        terms.native,
        terms.native_order,
        terms.open_fill,
        getattr(terms, "group", None),
        terms.settings.margin_method,
        float(terms.settings.entry_volume_cap_percent),
        float(terms.settings.slippage_ticks),
        tuple((c.get("secid"), c["tick_value"], c["tick_size"]) for c in terms.legs),
    )


def _get_or_build_scan_columns(
    rows: list[dict[str, Any]],
    terms: Terms,
    marks: dict[str, float],
    scan_cache: dict[Any, tuple[Any, ...]] | None,
    scan_key: Any,
) -> ScanColumns:
    n = len(rows)
    entry = scan_cache.get(scan_key) if scan_cache is not None else None
    if (
        entry is not None
        and entry[0] is rows
        and entry[1] is marks
        and entry[2] == _scan_terms_shape(terms)
    ):
        return cast(ScanColumns, entry[3])
    dates = [r["date"] for r in rows]
    prices = array("d", (positive(marks[d], "отметка LQDT") for d in dates))
    spreads = array("d", (float(r["spread"]) for r in rows))
    if terms.native:
        points = array("d", (terms.point(i) for i in range(n)))
        posted_units = array("d", (terms.posted_margin(i, 1) for i in range(n)))
    else:
        points = array("d", [1.0]) * n
        posted_units = array("d", (terms.posted_margin(i, 1) for i in range(n)))
    elig = array("B", (bool(r.get("mark_eligible", True)) for r in rows))
    entry_elig = array("B", (bool(r.get("entry_eligible", True)) for r in rows))
    exit_elig = array("B", (bool(r.get("exit_eligible", True)) for r in rows))
    cap_percent = float(terms.settings.entry_volume_cap_percent)
    volume_caps = array("i", (volume_cap_quantity(r, cap_percent) for r in rows))
    exit_spreads = array("d")
    exit_points = array("d")
    exit_cost_columns = tuple(array("d") for _ in _COST_KEYS)
    for i, row in enumerate(rows):
        if exit_elig[i]:
            fill = terms.execution_fill(i, at_open=terms.open_fill)
            _, costs = terms.at_fill(fill, i, at_open=terms.open_fill)
            if not costs.keys() <= set(_COST_KEYS):
                raise W0Error("C99 replay does not support this exit cost component.")
            _validate_costs(costs)
            exit_spreads.append(float(fill["spread_fill"]))
            exit_points.append(terms.fill_point(i, at_open=terms.open_fill))
            for key, column in zip(_COST_KEYS, exit_cost_columns, strict=True):
                column.append(float(costs.get(key, 0.0)))
        else:
            exit_spreads.append(float(row["spread"]))
            exit_points.append(terms.point(i))
            for column in exit_cost_columns:
                column.append(0.0)
    date_to_idx = {d: i for i, d in enumerate(dates)}
    cols: ScanColumns = (
        dates,
        prices,
        spreads,
        points,
        posted_units,
        elig,
        entry_elig,
        exit_elig,
        volume_caps,
        exit_spreads,
        exit_points,
        *exit_cost_columns,
        date_to_idx,
    )
    if scan_cache is not None:
        scan_cache[scan_key] = (rows, marks, _scan_terms_shape(terms), cols)
    return cols


def _build_single_trade_spec(
    trade: dict[str, Any],
    orig_idx: int,
    entry_idx: int,
    exit_idx: int,
    terms: Terms,
) -> tuple[Any, ...] | None:
    same_day = exit_idx == entry_idx
    open_at_end = bool(trade.get("open_at_end"))
    entry_margin, entry_costs = terms.at_fill(trade["entry"], entry_idx, at_open=terms.open_fill)
    if not entry_costs.keys() <= set(_COST_KEYS):
        return None
    positive(entry_margin, "ГО пары")
    _validate_costs(entry_costs)
    if exit_idx >= 0:
        _, exit_costs = terms.at_fill(
            trade["exit"],
            exit_idx,
            at_open=False if same_day else (terms.open_fill and not open_at_end),
        )
        if not exit_costs.keys() <= set(_COST_KEYS):
            return None
        exit_point = (
            terms.point(exit_idx)
            if same_day
            else terms.fill_point(exit_idx, at_open=terms.open_fill and not open_at_end)
        )
    else:
        exit_costs = {}
        exit_point = 1.0
    return (
        orig_idx,
        entry_idx,
        exit_idx,
        1 if trade["side"] == "long_spread" else -1,
        open_at_end,
        float(trade["entry"]["spread_fill"]),
        float(trade["exit"]["spread_fill"]),
        float(entry_margin),
        *(float(entry_costs.get(key, 0.0)) for key in _COST_KEYS),
        *(float(exit_costs.get(key, 0.0)) for key in _COST_KEYS),
        float(exit_point),
    )


def _pack_trade_specs(
    trades: list[dict[str, Any]], date_to_idx: dict[str, int], terms: Terms
) -> tuple[list[dict[str, Any]], list[tuple[Any, ...]]] | None:
    """Pack every intent into a trade spec; multiple intents may share an entry bar.

    Concurrent entries (including same date and same side) are allowed: the
    portfolio replay sizes each one against the wealth remaining after the trades
    already opened on that bar and the bar's volume cap (sub-issue #508).
    """
    intent_list: list[dict[str, Any]] = []
    trade_specs: list[tuple[Any, ...]] = []
    for trade in trades:
        entry_day = trade["entry"]["date"]
        entry_idx = date_to_idx.get(entry_day)
        if entry_idx is None:
            continue
        exit_idx = date_to_idx.get(trade["exit"]["date"], -1)
        spec = _build_single_trade_spec(trade, len(intent_list), entry_idx, exit_idx, terms)
        if spec is None:
            return None
        intent_list.append(trade)
        trade_specs.append(spec)
    trade_specs.sort(key=lambda item: item[1])
    return intent_list, trade_specs


class _ExitScheduleReplay:
    def __init__(
        self,
        intent_list: list[dict[str, Any]],
        accepted: list[ScalarAcceptedTrade],
        rows: list[dict[str, Any]],
        terms: Terms,
        *,
        payload: bool,
        funding_only: bool,
    ) -> None:
        self.intent_list = intent_list
        self.rows = rows
        self.terms = terms
        self.payload = payload
        self.funding_only = funding_only
        self.cap_percent = float(terms.settings.entry_volume_cap_percent)
        self.last_idx = len(rows) - 1
        date_to_idx = {row["date"]: i for i, row in enumerate(rows)}
        self.by_entry: dict[int, list[dict[str, Any]]] = {}
        self.plans: dict[int, dict[str, Any]] = {}
        for orig_idx, quantity, _margin in accepted:
            trade = intent_list[orig_idx]
            entry_idx = date_to_idx[trade["entry"]["date"]]
            state = {
                "orig_idx": orig_idx,
                "trade": trade,
                "entry_idx": entry_idx,
                "exit_idx": date_to_idx[trade["exit"]["date"]],
                "remaining": quantity,
                "open_at_end": bool(trade.get("open_at_end")),
                "costs": {},
            }
            self.plans[orig_idx] = {
                "events": [],
                "fills": [],
                "closed_quantity": 0,
                "remaining_quantity": quantity,
                "delay_bars": 0,
                "liquidity_unfilled": 0,
                "final_fill": deepcopy(trade["exit"]),
            }
            self.by_entry.setdefault(entry_idx, []).append(state)
        self.open_states: list[dict[str, Any]] = []

    def _fill_metadata(self, i: int) -> tuple[float | None, str | None, int]:
        reference_volume, source = reference_volume_and_source(self.rows[i])
        return reference_volume, source, volume_cap_quantity(self.rows[i], self.cap_percent)

    def _record_execution(
        self,
        state: dict[str, Any],
        i: int,
        quantity: int,
        fill: dict[str, Any],
        *,
        at_open: bool,
    ) -> None:
        plan = self.plans[state["orig_idx"]]
        state["remaining"] -= quantity
        plan["events"].append((i, quantity, True))
        plan["closed_quantity"] += quantity
        plan["remaining_quantity"] = state["remaining"]
        plan["delay_bars"] = max(plan["delay_bars"], i - state["exit_idx"])
        if not self.payload:
            return
        _, unit_costs = self.terms.at_fill(fill, i, at_open=at_open)
        costs = scaled_costs(unit_costs, quantity)
        add_costs(state["costs"], costs)
        reference_volume, source, volume_cap = self._fill_metadata(i)
        plan["fills"].append(
            {
                **fill,
                "costs": costs,
                "quantity": quantity,
                "remaining_quantity": state["remaining"],
                "reference_volume": reference_volume,
                "reference_volume_source": source,
                "volume_cap": volume_cap,
                "kind": "partial" if state["remaining"] else "final",
                "executed": True,
            }
        )
        plan["final_fill"] = {**fill, "costs": dict(state["costs"])}

    def _record_terminal(self, state: dict[str, Any], i: int, *, original: bool) -> None:
        trade = state["trade"]
        plan = self.plans[state["orig_idx"]]
        quantity = state["remaining"]
        fill = (
            deepcopy(trade["exit"])
            if original
            else self.terms.execution_fill(i, at_open=False)
        )
        costs: dict[str, float] = {}
        if self.payload and original and not self.funding_only:
            _, unit_costs = self.terms.at_fill(fill, i, at_open=False)
            costs = scaled_costs(unit_costs, quantity)
            add_costs(state["costs"], costs)
        plan["events"].append((i, quantity, False))
        plan["remaining_quantity"] = quantity
        if not original:
            plan["liquidity_unfilled"] = quantity
            plan["delay_bars"] = max(plan["delay_bars"], i - state["exit_idx"])
        if not self.payload:
            return
        reference_volume, source, volume_cap = self._fill_metadata(i)
        plan["fills"].append(
            {
                **fill,
                "costs": costs,
                "quantity": quantity,
                "remaining_quantity": quantity,
                "reference_volume": reference_volume,
                "reference_volume_source": source,
                "volume_cap": volume_cap,
                "kind": "terminal_mark",
                "executed": False,
            }
        )
        plan["final_fill"] = {**fill, "costs": dict(state["costs"])}

    def _regular_exits(self, i: int, capacity: int) -> int:
        row = self.rows[i]
        if not bool(row.get("exit_eligible", True)) or capacity <= 0:
            return capacity
        for state in tuple(self.open_states):
            if state["open_at_end"] or i < state["exit_idx"] or capacity <= 0:
                continue
            at_open = self.terms.open_fill
            fill = (
                deepcopy(state["trade"]["exit"])
                if i == state["exit_idx"]
                else self.terms.execution_fill(i, at_open=at_open)
            )
            quantity = min(state["remaining"], capacity)
            self._record_execution(state, i, quantity, fill, at_open=at_open)
            capacity -= quantity
            if not state["remaining"]:
                self.open_states.remove(state)
        return capacity

    def _entries(self, i: int, capacity: int) -> int:
        row = self.rows[i]
        for state in self.by_entry.get(i, []):
            self.open_states.append(state)
            cannot_exit = (
                state["open_at_end"]
                or state["exit_idx"] != i
                or not bool(row.get("exit_eligible", True))
                or capacity <= 0
            )
            if cannot_exit:
                continue
            quantity = min(state["remaining"], capacity)
            self._record_execution(
                state, i, quantity, deepcopy(state["trade"]["exit"]), at_open=False
            )
            capacity -= quantity
            if not state["remaining"]:
                self.open_states.remove(state)
        return capacity

    def _terminals(self, i: int) -> None:
        for state in tuple(self.open_states):
            original = state["open_at_end"] and i == state["exit_idx"]
            liquidity = (
                not state["open_at_end"] and i == self.last_idx and i >= state["exit_idx"]
            )
            if original or liquidity:
                self._record_terminal(state, i, original=original)
                self.open_states.remove(state)

    def run(self) -> dict[int, dict[str, Any]]:
        for i, row in enumerate(self.rows):
            capacity = volume_cap_quantity(row, self.cap_percent)
            capacity = self._regular_exits(i, capacity)
            self._entries(i, capacity)
            self._terminals(i)
        return self.plans


def _simulate_exit_schedules(
    intent_list: list[dict[str, Any]],
    accepted: list[ScalarAcceptedTrade],
    rows: list[dict[str, Any]],
    terms: Terms,
    *,
    payload: bool,
    funding_only: bool,
) -> dict[int, dict[str, Any]]:
    """Rebuild deterministic FIFO fills from accepted C quantities."""
    return _ExitScheduleReplay(
        intent_list,
        accepted,
        rows,
        terms,
        payload=payload,
        funding_only=funding_only,
    ).run()

def _scalar_margin_hurdle(
    acc_tuples: list[ScalarAcceptedTrade],
    plans: dict[int, dict[str, Any]],
    intent_list: list[dict[str, Any]],
    prices: Any,
    date_to_idx: dict[str, int],
    target_idx: int,
) -> float:
    if target_idx < 0:
        return 0.0
    total = 0.0
    for orig_idx, quantity, margin_rub in acc_tuples:
        entry_idx = date_to_idx[intent_list[orig_idx]["entry"]["date"]]
        if target_idx <= entry_idx:
            continue
        residual = quantity
        hurdle = 0.0
        for exit_idx, fill_quantity, _executed in plans[orig_idx]["events"]:
            if exit_idx > target_idx:
                break
            hurdle += margin_rub / quantity * fill_quantity * (
                prices[exit_idx] / prices[entry_idx] - 1.0
            )
            residual -= fill_quantity
        if residual:
            hurdle += margin_rub / quantity * residual * (
                prices[target_idx] / prices[entry_idx] - 1.0
            )
        total += round(hurdle, 2)
    return total


def _resolve_scalar_bounds(
    scalar_summary: tuple[str, str] | None, date_to_idx: dict[str, int], n_rows: int
) -> tuple[bool, int, int]:
    if scalar_summary is None:
        return False, 0, n_rows - 1
    s_i = date_to_idx.get(scalar_summary[0])
    e_i = date_to_idx.get(scalar_summary[1])
    if s_i is not None and e_i is not None and s_i <= e_i:
        return True, s_i, e_i
    return False, 0, n_rows - 1


def _hydrate_accepted_trades(
    intent_list: list[dict[str, Any]],
    acc_tuples: list[AcceptedTrade],
    plans: dict[int, dict[str, Any]],
    marks: dict[str, float],
    *,
    native: bool,
) -> list[dict[str, Any]]:
    accepted: list[dict[str, Any]] = []
    for (
        orig_idx,
        q,
        margin_rub,
        gross_rub,
        gross_static,
        ec0,
        ec1,
        ec2,
        xc0,
        xc1,
        xc2,
        has_xc,
        terminal_remaining,
        _actual_exit_idx,
    ) in acc_tuples:
        trade = intent_list[orig_idx]
        plan = plans[orig_idx]
        aggregate_exit_costs = (
            dict(zip(_COST_KEYS, (xc0, xc1, xc2), strict=True)) if has_xc else {}
        )
        final_fill = {**plan["final_fill"], "costs": aggregate_exit_costs}
        trade.update(
            number=len(accepted) + 1,
            quantity=q,
            margin_rub=margin_rub,
            gross_rub=gross_rub,
            planned_exit=deepcopy(trade["exit"]),
            exit=final_fill,
            exit_fills=plan["fills"],
            closed_quantity=plan["closed_quantity"],
            remaining_quantity=plan["remaining_quantity"],
            exit_liquidity_delay_bars=plan["delay_bars"],
        )
        if plan["liquidity_unfilled"]:
            trade["open_at_end"] = True
            trade["liquidity_unfilled_quantity"] = plan["liquidity_unfilled"]
        if terminal_remaining != plan["remaining_quantity"]:
            raise RuntimeError("C99 partial-exit terminal quantity diverged from payload replay")
        trade["entry"]["costs"] = dict(zip(_COST_KEYS, (ec0, ec1, ec2), strict=True))
        if native:
            trade["gross_rub_static"] = gross_static
            trade["_gross_static_scaled"] = True
        # Keep the C path's addition order rather than Python's compensated sum.
        hydrate_trade(
            trade,
            marks,
            ec0 + ec1 + ec2 + (xc0 + xc1 + xc2 if has_xc else 0.0),
            native=native,
        )
        accepted.append(trade)
    return accepted


def size_proof_fast_c(
    fc: Any,
    proof: dict[str, Any],
    terms: Terms,
    marks: dict[str, float],
    initial: float,
    *,
    scan_cache_pair: tuple[dict[Any, tuple[Any, ...]] | None, Any] = (None, None),
    scalar_summary: tuple[str, str] | None = None,
) -> bool:
    rows = proof["series"]
    if not rows:
        return False
    scan_cache, scan_key = scan_cache_pair
    columns = _get_or_build_scan_columns(rows, terms, marks, scan_cache, scan_key)
    date_to_idx = columns[-1]
    packed = _pack_trade_specs(proof["trades"], date_to_idx, terms)
    if packed is None:
        return False
    intent_list, trade_specs = packed
    has_funding = any(
        r.get("funding_rub") is not None or r.get("funding_contracts", 0) for r in rows
    )
    use_scalar, start_idx, end_idx = _resolve_scalar_bounds(scalar_summary, date_to_idx, len(rows))
    funding_only = carry_settlement(proof)
    static_point = terms.reference_point if terms.native else 1.0
    ledger_or_summary, acc_tuples = fc.size_proof_metrics(
        *columns[:-1],
        rows,
        trade_specs,
        float(initial),
        float(static_point),
        funding_only,
        has_funding,
        use_scalar,
        start_idx,
        end_idx,
    )
    basic_accepted: list[ScalarAcceptedTrade] = (
        acc_tuples if use_scalar else [(item[0], item[1], item[2]) for item in acc_tuples]
    )
    plans = _simulate_exit_schedules(
        intent_list,
        basic_accepted,
        rows,
        terms,
        payload=not use_scalar,
        funding_only=funding_only,
    )
    if use_scalar:
        (
            p0,
            end_price,
            end_wealth,
            end_cum_net,
            start_wealth,
            open_wealth,
            open_cum_net,
            open_topup_h,
            end_topup_h,
            twr_mant,
            twr_exp,
            any_twr_deficit,
            any_window_shortfall,
        ) = ledger_or_summary
        exposed = any(
            date_to_idx[intent_list[orig_idx]["entry"]["date"]] <= end_idx
            and plans[orig_idx]["events"][-1][0] >= start_idx
            for orig_idx, _quantity, _margin in basic_accepted
        )
        hurdle = _scalar_margin_hurdle(
            basic_accepted, plans, intent_list, columns[1], date_to_idx, end_idx
        ) - _scalar_margin_hurdle(
            basic_accepted, plans, intent_list, columns[1], date_to_idx, start_idx - 1
        )
        proof["_scalar_train_summary"] = (
            initial,
            p0,
            end_price,
            end_wealth,
            end_cum_net,
            start_wealth,
            bool(any_window_shortfall),
            exposed,
        )
        proof["_scalar_train_open_wealth"] = open_wealth
        proof["_scalar_train_open_cum_net"] = open_cum_net
        proof["_scalar_train_hurdle"] = hurdle
        proof["_scalar_train_open_topup_hurdle"] = open_topup_h
        proof["_scalar_train_end_topup_hurdle"] = end_topup_h
        proof["_scalar_train_twr"] = (twr_mant, int(twr_exp), bool(any_twr_deficit))
    else:
        proof["trades"] = _hydrate_accepted_trades(
            intent_list, acc_tuples, plans, marks, native=terms.native
        )
        proof["ledger"] = ledger_or_summary
    return True
