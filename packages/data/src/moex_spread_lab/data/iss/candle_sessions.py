"""Daily candle/history reconciliation; never an intraday trading-date mapping."""

from __future__ import annotations

import base64
import json
from collections.abc import Callable
from typing import Any, cast
from urllib.parse import urlencode

from moex_spread_lab.core.w0 import sha256_bytes

from .iss_candles import fetch_candle_series
from .iss_http import IssIntakeError, fetch_json_with_raw, parse_history_total, rows

FIELDS = ("TRADEDATE", "SECID", "BOARDID", "NUMTRADES", "VOLUME", "SETTLEPRICE")
SCHEMA = "iss-daily-candle-sessions.v1"


def session_url(query: dict[str, Any], start: int) -> str:
    stem = f"https://iss.moex.com/iss/history/engines/futures/markets/forts/boards/{query['board']}/securities/{query['secid']}.json"
    return (
        stem
        + "?"
        + urlencode(
            {
                "iss.meta": "off",
                "from": query["from"],
                "till": query["till"],
                "start": start,
                "history.columns": ",".join(FIELDS),
            }
        )
    )


def _receipt(url: str, received: str, digest: str, raw: bytes) -> dict[str, Any]:
    return {
        "url": url,
        "received_at": received,
        "raw_response_sha256": digest,
        "raw_base64": base64.b64encode(raw).decode("ascii"),
    }


def _page(
    payload: dict[str, Any], query: dict[str, Any], start: int, previous_total: int | None
) -> tuple[list[dict[str, Any]], int]:
    total = parse_history_total(payload, IssIntakeError, start)
    if previous_total is not None and total != previous_total:
        raise IssIntakeError("candle_history_unverified: history total changed")
    block = payload.get("history")
    if not isinstance(block, dict):
        raise IssIntakeError("candle_history_unverified: history block missing")
    block = cast(dict[str, Any], block)
    columns = block.get("columns")
    if not isinstance(columns, list) or not all(key in columns for key in FIELDS):
        raise IssIntakeError("candle_history_unverified: history columns missing")
    page = rows(block, "history")
    if start + len(page) > total or (not page and start < total):
        raise IssIntakeError("candle_history_unverified: incomplete history page")
    for row in page:
        _validate_row(row, query)
    return page, total


def _validate_row(row: dict[str, Any], query: dict[str, Any]) -> None:
    day = row["TRADEDATE"]
    count = row["NUMTRADES"]
    if row["SECID"] != query["secid"] or row["BOARDID"] != query["board"]:
        raise IssIntakeError("candle_history_unverified: instrument or board mismatch")
    if not isinstance(day, str) or not query["from"] <= day <= query["till"]:
        raise IssIntakeError("candle_history_unverified: date outside query")
    if count is not None and (type(count) is not int or count < 0):
        raise IssIntakeError("candle_history_unverified: invalid trade count")


def _ordered(values: list[dict[str, Any]]) -> None:
    days = [row["TRADEDATE"] for row in values]
    if days != sorted(set(days)):
        raise IssIntakeError("candle_history_unverified: duplicate or unordered dates")


def _classify(payload: dict[str, Any], history: list[dict[str, Any]]) -> dict[str, Any]:
    query = payload["candle_inventory"]["query"]
    candles = {
        row["begin"][:10]
        for row in payload["rows"]
        if query["from"] <= row["begin"][:10] <= query["till"]
    }
    missing = [row for row in history if row["TRADEDATE"] not in candles]
    published = {row["TRADEDATE"] for row in history}
    return {
        "missing_with_trades": [
            row["TRADEDATE"]
            for row in missing
            if row["NUMTRADES"] is not None and row["NUMTRADES"] > 0
        ],
        "no_trade_days": [row["TRADEDATE"] for row in missing if row["NUMTRADES"] == 0],
        "unknown_trade_count_days": [
            row["TRADEDATE"] for row in missing if row["NUMTRADES"] is None
        ],
        "candles_without_history": sorted(candles - published),
        "published_days": len(history),
    }


def reconcile_daily_candles(
    payload: dict[str, Any], *, timeout: float, opener: Callable[..., Any]
) -> dict[str, Any]:
    query = payload["candle_inventory"]["query"]
    if query["interval"] != 24:
        raise IssIntakeError("daily reconciliation requires daily candles")
    history: list[dict[str, Any]] = []
    receipts: list[dict[str, Any]] = []
    total = None
    while True:
        url = session_url(query, len(history))
        source, received, digest, raw = fetch_json_with_raw(url, timeout=timeout, opener=opener)
        page, total = _page(source, query, len(history), total)
        receipts.append(_receipt(url, received, digest, raw))
        history.extend(page)
        if len(history) == total:
            break
    _ordered(history)
    classification = _classify(payload, history)
    for day in classification["missing_with_trades"]:
        probe = fetch_candle_series(
            secid=query["secid"],
            board=query["board"],
            interval=24,
            from_date=day,
            till_date=day,
            retries=0,
            delay_seconds=0,
            timeout=timeout,
            opener=opener,
        )
        code = "candle_retrieval_gap" if probe["rows"] else "candle_source_inconsistent"
        raise IssIntakeError(
            f"{code}: {query['secid']} {day}; daily history reports trades but the original candle inventory has no bar"
        )
    if classification["candles_without_history"]:
        raise IssIntakeError(
            f"candle_history_unverified: {query['secid']} candles lack published history: {classification['candles_without_history']}"
        )
    return {
        "schema_version": SCHEMA,
        "query": query,
        "receipts": receipts,
        "classification": classification,
    }


def verified_daily_sessions(payload: dict[str, Any], start: str, end: str) -> bool:
    try:
        proof = payload["daily_sessions"]
        query = payload["candle_inventory"]["query"]
        if query["interval"] != 24 or proof["schema_version"] != SCHEMA or proof["query"] != query:
            return False
        if not query["from"] <= start <= end <= query["till"] or not proof["receipts"]:
            return False
        history: list[dict[str, Any]] = []
        total = None
        for receipt in proof["receipts"]:
            raw = base64.b64decode(receipt["raw_base64"], validate=True)
            if sha256_bytes(raw) != receipt["raw_response_sha256"] or receipt["url"] != session_url(
                query, len(history)
            ):
                return False
            page, total = _page(json.loads(raw), query, len(history), total)
            history.extend(page)
        _ordered(history)
        classification = _classify(payload, history)
        return (
            len(history) == total
            and classification == proof["classification"]
            and not classification["missing_with_trades"]
            and not classification["candles_without_history"]
        )
    except (KeyError, ValueError, TypeError, AttributeError):
        return False
