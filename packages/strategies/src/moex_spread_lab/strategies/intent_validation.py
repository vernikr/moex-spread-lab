"""Shared validation of plugin intent envelopes and event boundaries."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, field
from typing import Any, cast

from moex_spread_lab.core.contracts import StrategyIntentRun, StrategyPlugin, WindowSnapshot
from moex_spread_lab.core.w0 import W0Error

from .parameter_validation import require_finite_number


def build_date_index(
    rows: Sequence[Mapping[str, Any]],
    msg: str,
    parse: Callable[[Any], str] | None = None,
) -> tuple[list[str], dict[str, int]]:
    """Verify strictly increasing unique row dates and return ``(days, index)``."""
    if not rows:
        raise W0Error(msg)
    if parse is None:
        raw = [row.get("date") for row in rows]
        if any(not isinstance(day, str) or not day for day in raw):
            raise W0Error(msg)
        days = cast(list[str], raw)
    else:
        days = [parse(row.get("date")) for row in rows]
    if days != sorted(set(days)):
        raise W0Error(msg)
    return days, {day: i for i, day in enumerate(days)}


def evaluate_plugin_intents(
    plugin: StrategyPlugin,
    window: WindowSnapshot,
    params: dict[str, Any],
    fill: str,
    *,
    isolate: bool = True,
    msg: str = "Плагин вернул несогласованный набор сигналов.",
    tuple_msg: str | None = None,
) -> tuple[Mapping[str, Any], ...]:
    """Run ``plugin.evaluate_intents`` and verify its ``StrategyIntentRun`` envelope."""
    result: Any = (
        plugin.evaluate_intents(deepcopy(window), deepcopy(params), fill)
        if isolate
        else plugin.evaluate_intents(window, dict(params), fill)
    )
    if (
        not isinstance(result, StrategyIntentRun)
        or result.strategy_id != plugin.strategy_id
        or result.fill != fill
        or result.parameters != params
    ):
        raise W0Error(msg)
    intents: Any = result.intents
    if not isinstance(intents, tuple):
        raise W0Error(tuple_msg or msg)
    items = cast(tuple[Any, ...], intents)
    if any(not isinstance(item, Mapping) for item in items):
        raise W0Error("Некорректный сигнал плагина.")
    return cast(tuple[Mapping[str, Any], ...], items)


def validate_signal_payload(
    item: Mapping[str, Any],
    *,
    forbidden_reasons: frozenset[str],
) -> tuple[str, str, Mapping[str, Any]]:
    """Validate common ``side``, ``reason``, and ``signal`` fields of a spread intent."""
    side, reason, signal = item.get("side"), item.get("reason"), item.get("signal")
    if (
        side not in ("long_spread", "short_spread")
        or not isinstance(reason, str)
        or not reason
        or reason in forbidden_reasons
    ):
        raise W0Error("Некорректное направление или причина выхода.")
    if not isinstance(signal, Mapping):
        raise W0Error("Сигнал плагина должен содержать тип и дату.")
    sig = cast(Mapping[str, Any], signal)
    if not isinstance(sig.get("kind"), str) or not sig["kind"]:
        raise W0Error("Сигнал плагина должен содержать тип и дату.")
    require_finite_number(sig.get("value"), "Значение сигнала должно быть конечным числом.")
    return side, reason, sig


@dataclass
class IntentSpanTracker:
    """Validate ordered, uniquely dated entries without forbidding open-span overlap."""

    rows: list[dict[str, Any]]
    delay: int
    previous_entry: int = -1
    entry_days: set[str] = field(default_factory=set)

    def _check_order(
        self, indices: tuple[int, int, int], days: tuple[str, str], terminal_open: bool
    ) -> None:
        si, ei, xi = indices
        entry_day, _ = days
        if (
            si < 0
            or si > ei - self.delay
            or (xi <= ei and not terminal_open)
            or ei <= self.previous_entry
            or entry_day in self.entry_days
        ):
            raise W0Error("Нарушен порядок событий или причинность сигналов.")

    def check_and_advance(
        self,
        indices: tuple[int, int, int],
        days: tuple[str, str],
        *,
        forced: bool,
        terminal_open: bool = False,
    ) -> None:
        self._check_order(indices, days, terminal_open)
        si, ei, xi = indices
        entry_day, _ = days
        last = len(self.rows) - 1
        if (terminal_open and (xi != last or ei != xi)) or (forced and xi != last):
            raise W0Error("Некорректная конечная отметка позиции.")
        if not self.rows[si].get("signal_eligible", True) or not self.rows[ei].get(
            "entry_eligible", True
        ):
            raise W0Error("Сигнал или вход на недопустимом баре.")
        if not forced and not terminal_open and not self.rows[xi].get("exit_eligible", True):
            raise W0Error("Выход на недопустимом баре.")
        self.entry_days.add(entry_day)
        self.previous_entry = ei


__all__ = [
    "IntentSpanTracker",
    "build_date_index",
    "evaluate_plugin_intents",
    "require_finite_number",
    "validate_signal_payload",
]
