"""Availability envelopes must not masquerade as a trading calendar."""

import base64
import io
import json
from typing import ClassVar

import pytest

from moex_spread_lab.core.w0 import sha256_bytes
from moex_spread_lab.data.iss.candle_availability import fetch_candle_availability
from moex_spread_lab.data.iss.iss_http import IssIntakeError


class Response(io.BytesIO):
    headers: ClassVar = {"Content-Type": "application/json"}
    status = 200


def get(opener):
    return fetch_candle_availability("CRU3", board="RFUD", timeout=1, opener=opener)


def test_correct_routes_and_exact_raw_receipts_preserve_distinct_envelopes():
    calls = []

    def opener(request, timeout):
        calls.append(request.full_url)
        block = (
            {"dates": {"columns": ["from", "till"], "data": [["2022-11-02", "2023-09-21"]]}}
            if "/dates.json" in request.full_url
            else {
                "borders": {
                    "columns": ["begin", "end", "interval"],
                    "data": [["2022-11-16 14:00:00", "2023-09-21 13:00:00", 60]],
                }
            }
        )
        return Response(json.dumps(block, indent=2).encode())

    evidence = get(opener)
    assert "/iss/history/" in calls[0]
    assert "/iss/engines/" in calls[1]
    assert evidence["dates"]["envelopes"] == [{"from": "2022-11-02", "till": "2023-09-21"}]
    assert evidence["borders"]["envelopes"][0]["begin"] == "2022-11-16 14:00:00"
    for name in ("dates", "borders"):
        receipt = evidence[name]
        assert (
            sha256_bytes(base64.b64decode(receipt["raw_base64"])) == receipt["raw_response_sha256"]
        )
    assert "trading_days" not in evidence


@pytest.mark.parametrize(
    "block",
    [
        {"securities": {"columns": ["SECID"], "data": [["CRU3"]]}},
        {"dates": {"columns": [], "data": []}},
        {"dates": {"columns": ["from", "till"], "data": [["2023-01-01", "2022-01-01"]]}},
        {"dates": {"columns": ["from", "till"], "data": [["not-a-date", "not-a-date"]]}},
    ],
)
def test_successful_http_with_wrong_or_invalid_block_fails(block):
    with pytest.raises(IssIntakeError, match="availability"):
        get(lambda request, timeout: Response(json.dumps(block).encode()))


def test_empty_availability_is_retained_without_fabricating_dates():
    def opener(request, timeout):
        block = (
            {"dates": {"columns": ["from", "till"], "data": []}}
            if "/dates.json" in request.full_url
            else {"borders": {"columns": ["begin", "end", "interval"], "data": []}}
        )
        return Response(json.dumps(block).encode())

    result = get(opener)
    assert result["dates"]["envelopes"] == result["borders"]["envelopes"] == []
