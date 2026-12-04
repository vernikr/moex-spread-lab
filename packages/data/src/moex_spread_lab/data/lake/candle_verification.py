"""One receipt-bound verification rule for local candle files.

Reuse (`iss_refresh._covers`), the staging barrier (`refresh_staging`) and the
inputs manifest all judge the same raw JSON document with this rule, so a file
that one of them accepts cannot be rejected forever by another.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, cast

from moex_spread_lab.core.timeframes import get_timeframe

from ..iss.candle_coverage import verified_inventory
from ..iss.candle_sessions import verified_daily_sessions
from .bar_types import DataLakeError

CANDLE_SCHEMA = "iss-candles.v1"
UNVERIFIED = "candle_retrieval_unverified"


@dataclass(frozen=True)
class CandleProof:
    """The receipt-proven query scope of one file and its daily-session check."""

    start: str
    end: str
    sessions: bool | None  # None: intraday files carry no daily-session reconciliation

    def covers(self, start: str, end: str) -> bool:
        return self.start <= start <= end <= self.end


def prove_candle_file(payload: Any, *, secid: str, timeframe: str) -> CandleProof:
    """Raise `candle_retrieval_unverified` unless receipts prove the file's whole scope."""
    try:
        document = cast(dict[str, Any], payload)
        query = document["candle_inventory"]["query"]
        start, end = query["from"], query["till"]
        identity = (document["schema_version"], document["secid"], document["interval"])
    except (KeyError, TypeError) as exc:
        raise DataLakeError(UNVERIFIED) from exc
    interval = get_timeframe(timeframe).iss_interval
    if (
        identity != (CANDLE_SCHEMA, secid, interval)
        or not isinstance(start, str)
        or not isinstance(end, str)
        or not verified_inventory(document, start, end)
    ):
        raise DataLakeError(UNVERIFIED)
    sessions = verified_daily_sessions(document, start, end) if interval == 24 else None
    return CandleProof(start, end, sessions)


__all__ = ["CANDLE_SCHEMA", "UNVERIFIED", "CandleProof", "prove_candle_file"]
