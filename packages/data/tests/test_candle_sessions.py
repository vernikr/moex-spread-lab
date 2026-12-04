"""No-trade absences, contradictory sources, cursor integrity and receipt replay."""

import copy
import io
import json
from pathlib import Path
from typing import ClassVar
from urllib.parse import parse_qs, urlsplit

import pytest

from candle_evidence_fixtures import with_inventory
from moex_spread_lab.data.iss.candle_sessions import (
    FIELDS,
    reconcile_daily_candles,
    verified_daily_sessions,
)
from moex_spread_lab.data.iss.iss_http import CANDLE_FIELDS, IssIntakeError


class Response(io.BytesIO):
    status = 200
    headers: ClassVar = {"Content-Type": "application/json"}


def payload():
    return json.loads(
        with_inventory(
            json.dumps(
                {
                    "schema_version": "iss-candles.v1",
                    "secid": "CRU3",
                    "board": "RFUD",
                    "interval": 24,
                    "timeframe": "1d",
                    "from": "2022-11-16",
                    "till": "2022-11-30",
                    "rows": [
                        {"begin": f"{day} 00:00:00", "end": f"{day} 23:59:59", "close": 10}
                        for day in ("2022-11-16", "2022-11-30")
                    ],
                }
            ).encode()
        )
    )


def history_rows(missing_count=0):
    return [
        [day, "CRU3", "RFUD", count, None if count == 0 else 1, 10]
        for day, count in (
            ("2022-11-16", 1),
            ("2022-11-18", missing_count),
            ("2022-11-30", 1),
        )
    ]


def transport(values, *, short=False, probe_has_bar=False, total_override=None):
    calls = []

    def opener(request, timeout):
        calls.append(request.full_url)
        query = parse_qs(urlsplit(request.full_url).query)
        start = int(query["start"][0])
        if "/candles.json" in request.full_url:
            candles = (
                [[10, 10, 10, 10, 0, 1, "2022-11-18 00:00:00", "2022-11-18 23:59:59"]]
                if probe_has_bar and not start
                else []
            )
            return Response(
                json.dumps({"candles": {"columns": list(CANDLE_FIELDS), "data": candles}}).encode()
            )
        page = values[start : start + 1] if short else values[start:]
        return Response(
            json.dumps(
                {
                    "history": {"columns": list(FIELDS), "data": page},
                    "history.cursor": {
                        "columns": ["INDEX", "TOTAL"],
                        "data": [
                            [start, len(values) if total_override is None else total_override]
                        ],
                    },
                }
            ).encode()
        )

    return opener, calls


@pytest.mark.parametrize("short", [False, True])
def test_zero_trade_day_with_settlement_is_explained_without_filling(short):
    value = payload()
    before = copy.deepcopy(value["rows"])
    opener, calls = transport(history_rows(), short=short)
    value["daily_sessions"] = reconcile_daily_candles(value, timeout=1, opener=opener)
    assert value["daily_sessions"]["classification"]["no_trade_days"] == ["2022-11-18"]
    assert value["rows"] == before
    assert verified_daily_sessions(value, "2022-11-16", "2022-11-30")
    assert not any("/candles.json" in url for url in calls)
    assert len(calls) == (3 if short else 1)


def test_missing_trade_count_is_not_converted_to_zero():
    value = payload()
    opener, _ = transport(history_rows(None))
    value["daily_sessions"] = reconcile_daily_candles(value, timeout=1, opener=opener)
    classification = value["daily_sessions"]["classification"]
    assert classification["no_trade_days"] == []
    assert classification["unknown_trade_count_days"] == ["2022-11-18"]


@pytest.mark.parametrize(
    "probe_has_bar,code", [(True, "candle_retrieval_gap"), (False, "candle_source_inconsistent")]
)
def test_trades_without_daily_bar_require_targeted_probe_and_block(probe_has_bar, code):
    opener, calls = transport(history_rows(1), probe_has_bar=probe_has_bar)
    with pytest.raises(IssIntakeError, match=code + ": CRU3 2022-11-18"):
        reconcile_daily_candles(payload(), timeout=1, opener=opener)
    assert any("from=2022-11-18&till=2022-11-18" in url for url in calls)


@pytest.mark.parametrize("mutation", ["count", "identity", "cursor", "receipt", "classification"])
def test_receipt_replay_does_not_trust_summary_or_modified_evidence(mutation):
    value = payload()
    opener, _ = transport(history_rows())
    value["daily_sessions"] = reconcile_daily_candles(value, timeout=1, opener=opener)
    if mutation == "count":
        value["rows"].pop()
    elif mutation == "identity":
        value["daily_sessions"]["query"]["secid"] = "WRONG"
    elif mutation == "cursor":
        value["daily_sessions"]["receipts"] = []
    elif mutation == "receipt":
        value["daily_sessions"]["receipts"][0]["raw_response_sha256"] = "0" * 64
    else:
        value["daily_sessions"]["classification"]["no_trade_days"] = []
    assert not verified_daily_sessions(value, "2022-11-16", "2022-11-30")


def test_missing_middle_history_page_cannot_pass_cursor_barrier():
    opener, _ = transport(history_rows(), total_override=4)
    with pytest.raises(IssIntakeError, match="incomplete history page"):
        reconcile_daily_candles(payload(), timeout=1, opener=opener)


def test_hourly_civil_dates_are_never_interpreted_as_trading_dates():
    value = payload()
    value["candle_inventory"]["query"]["interval"] = 60
    with pytest.raises(IssIntakeError, match="requires daily"):
        reconcile_daily_candles(
            value,
            timeout=1,
            opener=lambda *_args, **_kwargs: pytest.fail("no hourly history probe"),
        )


def test_global_refresh_rejects_missing_daily_evidence_and_preserves_generation(
    tmp_path, monkeypatch
):
    from candle_evidence_fixtures import with_inventory
    from mart_test_fixtures import add_mart_support
    from moex_spread_lab.data import universe
    from moex_spread_lab.data.lake.refresh_orchestrator import (
        RefreshOptions,
        SegmentFetchResult,
        run_refresh,
    )

    monkeypatch.delenv("MOEX_OFFLINE_ONLY", raising=False)
    pair = {"pair_id": "NEAR/FAR", "near": "NEAR", "far": "FAR"}
    monkeypatch.setitem(universe.HISTORY_WINDOWS, pair["pair_id"], ("2022-11-16", "2022-11-30"))
    add_mart_support(tmp_path, ("NEAR", "FAR"))
    options = RefreshOptions(
        registry=(pair,), timeframes=("1d",), rate_limit_sec=0, as_of="2022-11-30"
    )

    def provider(seg, *, omit=False):
        files = {}
        for secid in ("NEAR", "FAR"):
            value = payload()
            value["secid"] = secid
            value = json.loads(with_inventory(json.dumps(value).encode()))
            if omit:
                value.pop("daily_sessions")
            files[f"data/w1/candles/{secid}_1d.json"] = json.dumps(value).encode()
        return SegmentFetchResult(True, payload_files=files)

    assert run_refresh(tmp_path, provider, options=options)["applied"]
    before = {
        str(path): path.read_bytes() for path in (tmp_path / "data/w1").rglob("*") if path.is_file()
    }
    report = run_refresh(tmp_path, lambda seg: provider(seg, omit=True), options=options)
    assert not report["applied"]
    assert report["segments"][0]["reason_code"] == "candle_history_unverified"
    assert all(Path(path).read_bytes() == raw for path, raw in before.items())


def test_source_candle_on_calendar_day_without_history_is_retained_not_misclassified():
    value = payload()
    value["rows"].insert(
        1, {"begin": "2022-11-19 00:00:00", "end": "2022-11-19 23:59:59", "close": 10}
    )
    value = json.loads(with_inventory(json.dumps(value).encode()))
    opener, calls = transport(history_rows())
    value["daily_sessions"] = reconcile_daily_candles(value, timeout=1, opener=opener)
    assert value["daily_sessions"]["classification"]["candles_without_history"] == ["2022-11-19"]
    assert len(value["rows"]) == 3
    assert verified_daily_sessions(value, "2022-11-16", "2022-11-30")
    assert not any("/candles.json" in url for url in calls)


def test_calendar_difference_is_disclosed_as_warning_not_a_failed_download():
    from moex_spread_lab.data.lake.refresh_orchestrator import _candle_session_warnings

    value = payload()
    value["daily_sessions"]["classification"]["candles_without_history"] = [
        "2025-08-16",
        "2025-08-17",
    ]
    warnings = _candle_session_warnings(
        {"data/w1/candles/CRU3_1d.json": json.dumps(value).encode()}
    )
    assert warnings[0]["reason_code"] == "candle_history_calendar_difference"
    assert warnings[0]["dates"] == ["2025-08-16", "2025-08-17"]
