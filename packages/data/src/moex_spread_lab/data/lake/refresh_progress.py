"""Measured refresh phases; percentages mark stages, not estimated wall time."""

from __future__ import annotations

from collections.abc import Callable, Generator
from contextlib import contextmanager
from time import monotonic
from typing import Any

from moex_spread_lab.core.constants import REFRESH_PCT_APPLYING, REFRESH_PCT_VALIDATING

Progress = Callable[[dict[str, Any]], None]


@contextmanager
def phase(progress: Progress | None, stage: str, percent: int, label: str) -> Generator[None]:
    started = monotonic()
    event = {"stage": stage, "percent": percent, "label": label}
    if progress:
        progress(event)
    try:
        yield
    finally:
        if progress:
            progress({**event, "phase_seconds": round(monotonic() - started, 4)})


def window_progress(progress: Progress | None, index: int, total: int) -> None:
    if progress:
        progress(
            {
                "stage": "validating",
                "percent": REFRESH_PCT_VALIDATING
                + (REFRESH_PCT_APPLYING - REFRESH_PCT_VALIDATING - 1) * index // max(1, total),
                "current": index,
                "total": total,
                "label": f"Проверка свечных окон: {index} из {total}",
            }
        )
