"""Query-bound candle inventories; retrieval proof is not a trading calendar."""

from __future__ import annotations

import base64
import binascii
import json
from typing import Any, cast

from moex_spread_lab.core.w0 import canonical_bytes, sha256_bytes

from .iss_http import CANDLE_FIELDS, candles_url, rows

SCHEMA = "iss-candle-inventory.v1"


def inventory_rows(values: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            key: (
                float(row[key])
                if key not in ("begin", "end") and row.get(key) is not None
                else row.get(key)
            )
            for key in CANDLE_FIELDS
        }
        for row in values
    ]


def seal_inventory(payload: dict[str, Any], receipts: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA,
        "query": {key: payload[key] for key in ("secid", "board", "interval", "from", "till")},
        "rows_sha256": sha256_bytes(canonical_bytes(inventory_rows(payload["rows"]))),
        "receipts": receipts,
        "session_gaps": "not_assessed",
    }


def _source_rows(payload: dict[str, Any], proof: dict[str, Any]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    receipts = proof["receipts"]
    if not isinstance(receipts, list) or not receipts:
        raise ValueError("missing candle receipts")
    receipts = cast(list[dict[str, Any]], receipts)
    for index, receipt in enumerate(receipts):
        raw = base64.b64decode(receipt["raw_base64"], validate=True)
        if sha256_bytes(raw) != receipt["raw_response_sha256"]:
            raise ValueError("candle receipt checksum mismatch")
        expected = candles_url(
            receipt["base_url"],
            payload["board"],
            payload["secid"],
            payload["interval"],
            payload["from"],
            payload["till"],
            len(result),
        )
        if receipt["url"] != expected:
            raise ValueError("candle receipt query mismatch")
        page = rows(json.loads(raw).get("candles"), "candles")
        if not page and index != len(receipts) - 1:
            raise ValueError("premature empty candle page")
        if page and index == len(receipts) - 1:
            raise ValueError("missing terminal candle page")
        result.extend(page)
    begins = [row["begin"] for row in result]
    if begins != sorted(set(begins)):
        raise ValueError("unordered or duplicate candle inventory")
    return inventory_rows(result)


def verified_inventory(payload: dict[str, Any], start: str, end: str) -> bool:
    """Fail closed for legacy, modified, truncated or differently scoped inventories."""
    try:
        proof = payload["candle_inventory"]
        if proof["schema_version"] != SCHEMA:
            return False
        query = proof["query"]
        if any(query[key] != payload[key] for key in ("secid", "board", "interval")):
            return False
        if not query["from"] <= start <= end <= query["till"]:
            return False
        source = _source_rows(query, proof)
        current = inventory_rows(
            [
                row
                for row in payload["rows"]
                if query["from"][:10] <= row["begin"][:10] <= query["till"][:10]
            ]
        )
        return source == current and sha256_bytes(canonical_bytes(current)) == proof["rows_sha256"]
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError, binascii.Error):
        return False
