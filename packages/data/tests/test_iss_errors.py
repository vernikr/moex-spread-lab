from __future__ import annotations

import json
import ssl
import unittest
import urllib.error
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

import pytest

from moex_spread_lab.data.iss.catalog import fetch_history
from moex_spread_lab.data.iss.iss_candles import fetch_candle_series
from moex_spread_lab.data.iss.iss_http import (
    CANDLE_FIELDS,
    IssHistoryError,
    IssHistoryStructureError,
    IssIntakeError,
    fetch_history_json,
    fetch_json_with_raw,
)


class _Response:
    """Minimal urllib-style response double for HTTP error-policy tests."""

    def __init__(self, body: bytes, *, status: int = 200):
        self._body = body
        self.status = status
        self.headers = {"Content-Type": "application/json"}

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> _Response:
        return self

    def __exit__(self, *args: object) -> bool:
        return False


class StructuredIssErrorTests(unittest.TestCase):
    def test_http_transport_and_cancellation_failures_have_structured_codes(self):
        url = "https://iss.moex.com/iss.json"
        status_cases = {
            401: "source_refused",
            403: "source_refused",
            404: "not_exists",
            408: "retryable",
            425: "retryable",
            429: "retryable",
            501: "retryable",
            599: "retryable",
            418: "invalid_data",
        }
        for status, code in status_cases.items():

            def opener(_request, timeout=None, *, status=status):
                return _Response(b"{}", status=status)

            with self.subTest(status=status), self.assertRaises(IssIntakeError) as ctx:
                fetch_json_with_raw(url, timeout=1, opener=opener)
            self.assertEqual(ctx.exception.reason_code, code)

        for status, code in ((404, "not_exists"), (429, "retryable")):

            def opener(_request, timeout=None, *, status=status):
                raise urllib.error.HTTPError(url, status, "ISS status", None, None)

            with self.subTest(http_error=status), self.assertRaises(IssIntakeError) as ctx:
                fetch_json_with_raw(url, timeout=1, opener=opener)
            self.assertEqual(ctx.exception.reason_code, code)

        failures = (
            (urllib.error.URLError(ssl.SSLError("untrusted certificate")), "tls_error"),
            (OSError("certificate verify failed in unrelated text"), "retryable"),
        )
        for failure, code in failures:

            def opener(_request, timeout=None, *, failure=failure):
                raise failure

            with self.subTest(failure=repr(failure)), self.assertRaises(IssIntakeError) as ctx:
                fetch_json_with_raw(url, timeout=1, opener=opener)
            self.assertEqual(ctx.exception.reason_code, code)

        for error_type in (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):

            def opener(_request, timeout=None, *, error_type=error_type):
                raise error_type("caller disconnected")

            with self.subTest(error_type=error_type), self.assertRaises(error_type):
                fetch_json_with_raw(url, timeout=1, opener=opener)

    def test_history_retries_only_structured_transient_failures(self):
        calls = 0

        def transient_then_ok(_request, timeout=None):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise urllib.error.HTTPError(
                    "https://iss.moex.com/history.json", 429, "rate limited", None, None
                )
            return _Response(b'{"history":{"columns":[],"data":[]}}')

        with patch("moex_spread_lab.data.iss.iss_http.time.sleep") as sleep:
            payload, _ = fetch_history_json(
                "https://iss.moex.com/history.json", opener=transient_then_ok
            )
        self.assertEqual(payload, {"history": {"columns": [], "data": []}})
        self.assertEqual(calls, 2)
        sleep.assert_called_once()

        permanent_calls = 0

        def not_found(_request, timeout=None):
            nonlocal permanent_calls
            permanent_calls += 1
            raise urllib.error.HTTPError(
                "https://iss.moex.com/history.json", 404, "not found", None, None
            )

        with (
            patch("moex_spread_lab.data.iss.iss_http.time.sleep") as sleep,
            self.assertRaises(IssHistoryError) as ctx,
        ):
            fetch_history_json("https://iss.moex.com/history.json", opener=not_found)
        self.assertEqual(ctx.exception.reason_code, "not_exists")
        self.assertEqual(permanent_calls, 1)
        sleep.assert_not_called()

        tls_calls = 0

        def tls_failure(_request, timeout=None):
            nonlocal tls_calls
            tls_calls += 1
            raise urllib.error.URLError(ssl.SSLError("TLS handshake failed"))

        with (
            patch("moex_spread_lab.data.iss.iss_http.time.sleep") as sleep,
            self.assertRaises(IssHistoryError) as ctx,
        ):
            fetch_history_json("https://iss.moex.com/history.json", opener=tls_failure)
        self.assertEqual(ctx.exception.reason_code, "tls_error")
        self.assertEqual(tls_calls, 1)
        sleep.assert_not_called()

        for error_type in (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):

            def cancelled(_request, timeout=None, *, error_type=error_type):
                raise error_type("caller disconnected")

            with (
                patch("moex_spread_lab.data.iss.iss_http.time.sleep") as sleep,
                self.assertRaises(error_type),
            ):
                fetch_history_json("https://iss.moex.com/history.json", opener=cancelled)
            sleep.assert_not_called()

    def test_history_conflicting_duplicate_date_is_rejected_including_board_identity(self):
        columns = ["TRADEDATE", "SECID", "BOARDID", "SETTLEPRICE"]
        for duplicate_board, duplicate_settle in (("RFUD", 999), ("OTHER", 99)):

            def opener(url, timeout, board=duplicate_board, settle=duplicate_settle):
                start = int(parse_qs(urlparse(url).query)["start"][0])
                data = (
                    [[f"2026-01-{i:03}", "TEST", "RFUD", i] for i in range(100)]
                    if start == 0
                    else [
                        ["2026-01-099", "TEST", board, settle],
                        ["2026-02-01", "TEST", "RFUD", 1],
                    ]
                )
                return _Response(
                    json.dumps(
                        {
                            "history": {"columns": columns, "data": data},
                            "history.cursor": {"columns": ["TOTAL"], "data": [[102]]},
                        }
                    ).encode()
                )

            with (
                self.subTest(board=duplicate_board, settle=duplicate_settle),
                self.assertRaisesRegex(
                    IssHistoryStructureError,
                    "conflicting duplicate EOD history date.*2026-01-099",
                ) as ctx,
            ):
                fetch_history("TEST", "2026-01-01", "2026-02-01", opener=opener, delay_seconds=0)
            self.assertEqual(ctx.exception.reason_code, "candle_history_unverified")


def test_candle_series_retries_rate_limits_but_not_permanent_http_errors(monkeypatch):
    from moex_spread_lab.data.iss import iss_candles

    monkeypatch.setattr(iss_candles.time, "sleep", lambda _seconds: None)
    calls: list[int] = []
    body = json.dumps({"candles": {"columns": list(CANDLE_FIELDS), "data": []}}).encode()

    def transient_then_ok(_request, timeout=None):
        status = 429 if not calls else 200
        calls.append(status)
        return _Response(body, status=status)

    result = fetch_candle_series(
        secid="TEST",
        interval=60,
        from_date="2026-01-01",
        till_date="2026-01-02",
        delay_seconds=0,
        retries=2,
        opener=transient_then_ok,
    )
    assert result["rows"] == []
    assert calls == [429, 200]

    calls.clear()

    def forbidden(_request, timeout=None):
        calls.append(403)
        return _Response(body, status=403)

    with pytest.raises(IssIntakeError) as ctx:
        fetch_candle_series(
            secid="TEST",
            interval=60,
            from_date="2026-01-01",
            till_date="2026-01-02",
            delay_seconds=0,
            retries=2,
            opener=forbidden,
        )
    assert ctx.value.reason_code == "source_refused"
    assert calls == [403]
