from __future__ import annotations

import json
from urllib.parse import parse_qs, urlparse

import pytest

from moex_spread_lab.data.iss.catalog import fetch_history
from moex_spread_lab.data.iss.iss_http import IssHistoryStructureError


class _Response:
    status = 200

    def __init__(self, body: bytes):
        self.body = body
        self.headers = {"Content-Type": "application/json"}

    def read(self) -> bytes:
        return self.body

    def __enter__(self) -> _Response:
        return self

    def __exit__(self, *_args: object) -> bool:
        return False


@pytest.mark.parametrize(("duplicate_board", "duplicate_close"), [("RFUD", 999), ("OTHER", 99)])
def test_conflicting_duplicate_history_date_is_rejected(duplicate_board, duplicate_close):
    columns = ["TRADEDATE", "SECID", "BOARDID", "CLOSE"]

    def opener(url, timeout, board=duplicate_board, close=duplicate_close):
        start = int(parse_qs(urlparse(url).query)["start"][0])
        data = (
            [[f"2026-01-{i:03}", "TEST", "RFUD", i] for i in range(100)]
            if start == 0
            else [
                ["2026-01-099", "TEST", board, close],
                ["2026-02-01", "TEST", "RFUD", 1],
            ]
        )
        body = json.dumps(
            {
                "history": {"columns": columns, "data": data},
                "history.cursor": {"columns": ["TOTAL"], "data": [[102]]},
            }
        ).encode()
        return _Response(body)

    with pytest.raises(
        IssHistoryStructureError,
        match="conflicting duplicate EOD history date for TEST: 2026-01-099",
    ):
        fetch_history(
            "TEST",
            "2026-01-01",
            "2026-02-01",
            opener=opener,
            delay_seconds=0,
        )
