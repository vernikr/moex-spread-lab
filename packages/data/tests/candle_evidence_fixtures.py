"""Synthetic source receipts for tests that intentionally bypass the HTTP adapter."""

import base64
import json
from urllib.parse import urlsplit

from moex_spread_lab.core.w0 import sha256_bytes
from moex_spread_lab.data.iss.candle_coverage import seal_inventory
from moex_spread_lab.data.iss.candle_sessions import FIELDS, SCHEMA, session_url
from moex_spread_lab.data.iss.iss_http import CANDLE_FIELDS, candles_url


def with_inventory(raw: bytes) -> bytes:
    payload = json.loads(raw)
    payload.setdefault("board", "RFUD")
    payload.setdefault("from", "2000-01-01")
    payload.setdefault("till", "2100-01-01")
    receipts = []
    for start, values in ((0, payload["rows"]), (len(payload["rows"]), [])):
        source = json.dumps(
            {
                "candles": {
                    "columns": list(CANDLE_FIELDS),
                    "data": [[row.get(key) for key in CANDLE_FIELDS] for row in values],
                }
            }
        ).encode()
        base = "https://iss.moex.com"
        receipts.append(
            {
                "base_url": base,
                "url": candles_url(
                    base,
                    payload["board"],
                    payload["secid"],
                    payload["interval"],
                    payload["from"],
                    payload["till"],
                    start,
                ),
                "received_at": "2026-01-01T00:00:00+00:00",
                "raw_response_sha256": sha256_bytes(source),
                "raw_base64": base64.b64encode(source).decode(),
            }
        )
    payload["candle_inventory"] = seal_inventory(payload, receipts)
    if payload["interval"] == 24:
        query = payload["candle_inventory"]["query"]
        days = sorted({row["begin"][:10] for row in payload["rows"]})
        source = json.dumps(session_payload(payload["secid"], days)).encode()
        payload["daily_sessions"] = {
            "schema_version": SCHEMA,
            "query": query,
            "receipts": [
                {
                    "url": session_url(query, 0),
                    "received_at": "2026-01-01T00:00:00+00:00",
                    "raw_response_sha256": sha256_bytes(source),
                    "raw_base64": base64.b64encode(source).decode(),
                }
            ],
            "classification": {
                "missing_with_trades": [],
                "no_trade_days": [],
                "unknown_trade_count_days": [],
                "candles_without_history": [],
                "published_days": len(days),
            },
        }
    return json.dumps(payload).encode()


def availability_response(url):
    if "/dates.json" in url:
        return {"dates": {"columns": ["from", "till"], "data": [["2000-01-01", "2100-01-01"]]}}
    if "/candleborders.json" in url:
        return {
            "borders": {
                "columns": ["begin", "end", "interval"],
                "data": [
                    ["2000-01-01 00:00:00", "2100-01-01 23:59:59", interval]
                    for interval in (24, 60)
                ],
            }
        }
    return None


def session_payload(secid, days):
    return {
        "history": {
            "columns": list(FIELDS),
            "data": [[day, secid, "RFUD", 1, 1, 100] for day in days],
        },
        "history.cursor": {"columns": ["INDEX", "TOTAL"], "data": [[0, len(days)]]},
    }


def session_response(url):
    if "/boards/RFUD/" in url and "NUMTRADES" in url:
        secid = urlsplit(url).path.rsplit("/", 1)[-1].removesuffix(".json")
        return session_payload(secid, ["2026-06-01", "2026-06-02"])
    return None
