"""Production route/provider wiring: only the ISS HTTP transport is replaced."""

from __future__ import annotations

import io
import json
import threading
import urllib.request
from dataclasses import replace
from datetime import date
from functools import partial
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from typing import ClassVar

from candle_evidence_fixtures import session_response
from moex_spread_lab.data import universe
from moex_spread_lab.data.lake import iss_refresh, refresh_orchestrator
from moex_spread_lab.strategies.pair_screener import ScreenerInputs
from moex_spread_lab.web.server import ScreenerStore, make_handler


class IssResponse(io.BytesIO):
    status = 200
    headers: ClassVar = {"Content-Type": "application/json"}


def transport(request, *, calls, **_kwargs):
    assert "/dates.json" not in request.full_url, request.full_url
    assert "/candleborders.json" not in request.full_url, request.full_url
    metadata = session_response(request.full_url)
    if metadata is not None:
        return IssResponse(json.dumps(metadata).encode())
    calls.append(request.full_url)
    if "/iss/history/" in request.full_url:
        secid = request.full_url.rsplit("/", 1)[-1].split(".")[0]
        return IssResponse(
            json.dumps(
                {
                    "history": {
                        "columns": ["TRADEDATE", "SECID", "SETTLEPRICE", "SWAPRATE"],
                        "data": [
                            ["2026-06-01", secid, 100, 0.25],
                            ["2026-06-02", secid, 101, 0.0],
                        ],
                    },
                    "history.cursor": {"columns": ["INDEX", "TOTAL"], "data": [[0, 2]]},
                }
            ).encode()
        )
    if "/candles." not in request.full_url:
        secid = request.full_url.rsplit("/", 1)[-1].split(".")[0]
        if "/engines/" not in request.full_url:
            description = {
                "SECID": secid,
                "LOTSIZE": "1",
                "UNIT": "в российских рублях за 1 единицу",
                "LSTDELDATE": "2027-01-01",
            }
            return IssResponse(
                json.dumps(
                    {
                        "description": {
                            "columns": ["name", "value"],
                            "data": list(description.items()),
                        }
                    }
                ).encode()
            )
        fields = ["SECID", "LASTDELDATE", "LOTVOLUME", "MINSTEP", "STEPPRICE", "INITIALMARGIN"]
        return IssResponse(
            json.dumps(
                {
                    "securities": {
                        "columns": fields,
                        "data": [[secid, "2027-01-01", 1, 1, 1, 100]],
                    },
                    "marketdata": {"columns": [], "data": []},
                }
            ).encode()
        )
    fields = ["begin", "end", "open", "close", "high", "low", "value", "volume"]
    rows = [
        [f"2026-06-0{i} 10:00:00", f"2026-06-0{i} 10:59:59", 100, 100, 100, 100, 200, 2]
        for i in (1, 2)
    ]
    return IssResponse(
        json.dumps(
            {
                "candles": {
                    "columns": fields,
                    "data": rows if "start=0" in request.full_url else [],
                }
            }
        ).encode()
    )


def test_production_http_route_reaches_iss_and_publishes(tmp_path, monkeypatch):
    # Keep the production route and refresh logic, but skip production rate-limit
    # sleeps for the in-memory ISS transport (996 fake requests in this fixture).
    run_refresh = refresh_orchestrator.run_refresh
    refresh_defaults = dict(run_refresh.__kwdefaults__ or {})
    refresh_defaults["options"] = replace(
        refresh_defaults["options"], rate_limit_sec=0.0, sleep_fn=lambda _delay: None
    )
    monkeypatch.setattr(run_refresh, "__kwdefaults__", refresh_defaults)
    monkeypatch.setattr(iss_refresh, "ISS_DELAY_S", 0.0)
    monkeypatch.delenv("MOEX_OFFLINE_ONLY", raising=False)
    for pair in universe.PAIRS:
        monkeypatch.setitem(universe.HISTORY_WINDOWS, pair["pair_id"], ("2026-06-01", "2026-06-02"))

    class RefreshDay(date):
        @classmethod
        def today(cls):  # the route refreshes "as of today"; pin the horizon (#459)
            return cls(2026, 6, 2)

    monkeypatch.setattr(refresh_orchestrator, "date", RefreshDay)
    calls = []
    for name in ("spread-history-cache", "carry-history-cache", "carry-screen-history-cache"):
        (tmp_path / "data" / name).mkdir(parents=True, exist_ok=True)
    benchmark = tmp_path / "data/benchmark/lqdt-lineage.json"
    benchmark.parent.mkdir(parents=True, exist_ok=True)
    benchmark.write_text(
        json.dumps(
            {
                "schema_version": "lqdt-lineage.v1",
                "rows": [
                    {
                        "date": "2026-01-01",
                        "price": 1.0,
                        "source_kind": "observed",
                        "source_ticker": "LQDT",
                    }
                ],
            }
        )
    )

    monkeypatch.setattr(urllib.request, "urlopen", partial(transport, calls=calls))
    store = ScreenerStore(ScreenerInputs(tmp_path))
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(store))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    conn = HTTPConnection("127.0.0.1", server.server_port, timeout=90)
    try:
        conn.request("POST", "/api/data/refresh", "{}", {"Content-Type": "application/json"})
        response = conn.getresponse()
        report = json.loads(response.read())
        assert response.status == 200, report
        assert report["applied"], report
        assert len(calls) > 2
        assert any("/iss/history/" in url for url in calls)
        assert report["total_required_history"] == sum("/iss/history/" in url for url in calls)
        assert (
            len(json.loads((tmp_path / "data/w1/history-requirements.json").read_text())["queries"])
            == report["total_required_history"]
        )
        assert all(url.startswith("https://iss.moex.com/") for url in calls)
        conn.request("GET", "/api/data/refresh/status")
        response = conn.getresponse()
        info = json.loads(response.read())
        assert info["last_report"]["last_successful_check"]
        assert not info["running"]
        assert info["coverage"]["pairs_ready"] == info["coverage"]["pairs_total"]
        assert info["coverage"]["h1_till"] == "2026-06-02"
        assert info["coverage"]["contracts_missing"] == []
    finally:
        conn.close()
        server.shutdown()
        server.server_close()
        store.close()
        thread.join(5)
