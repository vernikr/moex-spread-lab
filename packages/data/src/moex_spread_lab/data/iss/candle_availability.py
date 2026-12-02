"""History/candle availability envelopes, never a daily or hourly calendar."""

from __future__ import annotations

import base64
from collections.abc import Callable
from datetime import date, datetime
from typing import Any

from .iss_http import IssIntakeError, fetch_json_with_raw, is_safe_component, rows


def _envelopes(payload: dict[str, Any], block: str) -> list[dict[str, Any]]:
    if block not in payload:
        raise IssIntakeError(f"candle availability missing {block} block")
    required = {"from", "till"} if block == "dates" else {"begin", "end", "interval"}
    if not isinstance(payload[block], dict) or not required <= set(
        payload[block].get("columns", [])
    ):
        raise IssIntakeError(f"candle availability missing {block} columns")
    result = rows(payload[block], block)
    for row in result:
        _validate_envelope(row, block)
    return result


def _validate_envelope(row: dict[str, Any], block: str) -> None:
    start, end = (
        (row.get("from"), row.get("till"))
        if block == "dates"
        else (row.get("begin"), row.get("end"))
    )
    try:
        if not isinstance(start, str) or not isinstance(end, str) or start > end:
            raise ValueError("invalid bounds")
        if block == "dates":
            date.fromisoformat(start)
            date.fromisoformat(end)
        else:
            datetime.fromisoformat(start)
            datetime.fromisoformat(end)
            if type(row.get("interval")) is not int or row["interval"] <= 0:
                raise ValueError("invalid interval")
    except ValueError as exc:
        raise IssIntakeError(f"invalid candle availability {block}") from exc


def fetch_candle_availability(
    secid: str,
    *,
    board: str,
    timeout: float,
    opener: Callable[..., Any],
) -> dict[str, Any]:
    if not is_safe_component(secid) or not is_safe_component(board):
        raise IssIntakeError("invalid availability identity")
    stem = f"engines/futures/markets/forts/boards/{board}/securities/{secid}"
    result: dict[str, Any] = {
        "schema_version": "iss-candle-availability.v1",
        "secid": secid,
        "board": board,
    }
    for block, path in (("dates", f"history/{stem}/dates"), ("borders", f"{stem}/candleborders")):
        url = f"https://iss.moex.com/iss/{path}.json?iss.meta=off"
        payload, received, digest, raw = fetch_json_with_raw(url, timeout=timeout, opener=opener)
        result[block] = {
            "envelopes": _envelopes(payload, block),
            "url": url,
            "received_at": received,
            "raw_response_sha256": digest,
            "raw_base64": base64.b64encode(raw).decode("ascii"),
        }
    return result
