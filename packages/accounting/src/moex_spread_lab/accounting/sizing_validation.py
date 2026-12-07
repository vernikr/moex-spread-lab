"""Input preparation and validation for causal proof sizing."""

from __future__ import annotations

from copy import deepcopy
from typing import Any, cast

from moex_spread_lab.core.w0 import W0Error


def working_copy(unit: dict[str, Any], *, metrics_only: bool, copy_unit: bool) -> dict[str, Any]:
    """`copy_unit` must hold for the metrics-only path too: both engines write into trades."""
    if not copy_unit:
        return unit
    if not metrics_only:
        return deepcopy(unit)
    return {
        **unit,
        "selection": dict(unit["selection"]),
        "trades": deepcopy(unit.get("trades") or []),
    }


def require_executable_exits(proof: dict[str, Any]) -> None:
    """A planned exit must fall on a row the strategy can actually trade out of."""
    series = cast(list[dict[str, Any]], proof.get("series") or [])
    trades = cast(list[dict[str, Any]], proof.get("trades") or [])
    rows = {row["date"]: row for row in series}
    for trade in trades:
        if trade.get("open_at_end"):
            continue
        exit_date = trade["exit"]["date"]
        row = rows.get(exit_date)
        if row is None:
            raise W0Error(f"Плановая дата выхода {exit_date} отсутствует в окне расчёта.")
        if not bool(row.get("exit_eligible", True)):
            raise W0Error(
                f"Плановая дата выхода {exit_date} не исполнима (exit_eligible=False); "
                "перенесите выход на исполнимый день."
            )


def require_lqdt_marks(proof: dict[str, Any], marks: dict[str, float]) -> None:
    """Every dated side needs a mark, otherwise the carry overlay cannot be priced."""
    trades = cast(list[dict[str, Any]], proof.get("trades") or [])
    for trade in trades:
        for side in ("entry", "exit"):
            date = trade[side]["date"]
            if date not in marks:
                raise W0Error(f"Нет отметки ЛКДТ на дату {date} для расчёта надбавки на ГО.")


__all__ = ["require_executable_exits", "require_lqdt_marks", "working_copy"]
