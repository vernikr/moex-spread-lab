"""Bounded property-based C/Python parity for the calendar-zscore scan (#497).

Supplements — never replaces — the fixed equivalence suite: golden tests,
recovery tests and trial counts elsewhere are untouched. One invariant is
piloted here: for bounded generated calendar rows, the C `_fastcore` path and
the pure-Python fallback of ``zscore_trades`` produce the same canonical
outcome (value or failure mode).

The run is deterministic (``derandomize``) so CI results are reproducible; if
ever a mismatch is found, Hypothesis shrinks it and the minimized example is
pinned with ``@example`` as a permanent regression case.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from datetime import date, timedelta
from typing import Any
from unittest.mock import patch

from hypothesis import given, settings
from hypothesis import strategies as st

from moex_spread_lab.core._fastcore_loader import load_fastcore
from moex_spread_lab.strategies.calendar_zscore.engine import zscore_trades

# Same parameters as the fixed parity test — only the rows vary.
_ZSCORE_KWARGS: dict[str, Any] = {
    "delay": 1,
    "fill": "open",
    "entry_z": 0.7,
    "exit_z": 0.2,
    "window": 3,
}


def _canon(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _outcome(call: Callable[[], object]) -> tuple[str, str]:
    """Observable behaviour of one side: canonical value or exception type."""
    try:
        return ("ok", _canon(call()))
    except Exception as exc:  # noqa: BLE001 - parity must compare failure modes too
        return ("err", type(exc).__name__)


def _side(call: Callable[[], object], *, disable_c: bool) -> tuple[str, str]:
    with patch.dict(os.environ, {}, clear=False):
        if disable_c:
            os.environ["MOEX_PROOF_DISABLE_C"] = "1"
        else:
            os.environ.pop("MOEX_PROOF_DISABLE_C", None)
        return _outcome(call)


@st.composite
def calendar_rows(draw: st.DrawFn) -> list[dict[str, object]]:
    """Bounded, valid-shape calendar rows: 1..40 rows, finite float64 fields."""
    size = draw(st.integers(min_value=1, max_value=40))
    base = date(2026, 1, 1)
    finite = st.floats(allow_nan=False, allow_infinity=False, width=64)
    rows: list[dict[str, object]] = []
    for index in range(size):
        rows.append(
            {
                "date": (base + timedelta(days=index)).isoformat(),
                "spread": draw(finite),
                "open_spread": draw(finite),
                "dev_pp": draw(finite),
                "days_to_near_expiry": draw(st.integers(min_value=-5, max_value=40)),
                "dividend_in_window": draw(st.booleans()),
                "signal_eligible": draw(st.booleans()),
            }
        )
    return rows


@given(rows=calendar_rows())
@settings(max_examples=60, deadline=None, derandomize=True, print_blob=True)
def test_calendar_zscore_native_matches_fallback_property(rows: list[dict[str, object]]) -> None:
    assert load_fastcore() is not None, "_fastcore must load for the parity property"
    native = _side(lambda: zscore_trades(rows, **_ZSCORE_KWARGS), disable_c=False)
    fallback = _side(lambda: zscore_trades(rows, **_ZSCORE_KWARGS), disable_c=True)
    assert native == fallback, (
        "C/Python parity mismatch for calendar_zscore; pin the shrunk example "
        f"with @example: native={native!r} fallback={fallback!r}"
    )
