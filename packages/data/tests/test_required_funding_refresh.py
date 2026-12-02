"""Funding history is a required atomic input, not an incidental legacy cache snapshot."""

from __future__ import annotations

import json
from dataclasses import replace
from urllib.parse import urlsplit
from urllib.request import Request

import pytest

from mart_test_fixtures import add_mart_support
from moex_spread_lab.data import universe
from moex_spread_lab.data.iss import iss_http
from moex_spread_lab.data.lake import refresh_publication
from moex_spread_lab.data.lake.history_refresh import (
    HISTORY_GENERATION,
    HISTORY_REQUIREMENTS,
    prepare_history,
    required_history,
    validate_required_history,
)
from moex_spread_lab.data.lake.iss_refresh import make_iss_fetcher
from moex_spread_lab.data.lake.mart_reader import MartReader
from moex_spread_lab.data.lake.refresh_orchestrator import RefreshOptions, run_refresh
from test_global_refresh_live import JsonResponse, candle_transport, file_snapshot

PAIR = universe.PAIRS[0]
FIRST, LAST = "2026-06-01", "2026-06-02"


@pytest.fixture
def options(tmp_path, monkeypatch):
    monkeypatch.delenv("MOEX_OFFLINE_ONLY", raising=False)
    monkeypatch.setitem(universe.HISTORY_WINDOWS, PAIR["pair_id"], (FIRST, LAST))
    monkeypatch.setattr(iss_http.time, "sleep", lambda _: None)
    add_mart_support(tmp_path, (PAIR["near"], PAIR["far"]))
    return RefreshOptions(registry=(PAIR,), timeframes=("1d",), sleep_fn=lambda _: None)


def _transport(calls, *, fail=None, rate=0.25, total=2, missing_field=False):
    candles = candle_transport(calls)

    def open_response(request, **kwargs):
        url = request.full_url
        if (
            "/iss/history/" not in url
            or "/dates.json" in url
            or ("NUMTRADES" in url and "/boards/RFUD/" in url)
        ):
            return candles(request, **kwargs)
        calls.append(url)
        secid = urlsplit(url).path.rsplit("/", 1)[-1].removesuffix(".json")
        if secid == fail:
            raise OSError("simulated unavailable instrument")
        fields = ["TRADEDATE", "SECID", "SETTLEPRICE", "SWAPRATE"]
        rows = [[FIRST, secid, 100, rate], [LAST, secid, 101, 0.0]]
        if missing_field:
            fields = fields[:-1]
            rows = [r[:-1] for r in rows]
        return JsonResponse(
            json.dumps(
                {
                    "history": {"columns": fields, "data": rows if total else []},
                    "history.cursor": {"columns": ["INDEX", "TOTAL"], "data": [[0, total]]},
                }
            ).encode()
        )

    return open_response


def _refresh(root, options, calls, **kwargs):
    return run_refresh(
        root,
        make_iss_fetcher(root, options=options, opener=_transport(calls, **kwargs)),
        options=options,
    )


def _history_reports(report):
    return [r for r in report["segments"] if r["id"].startswith("history:")]


def test_plan_exact_consumer_windows_deduplicated_across_timeframes(options):
    segments = [
        {**PAIR, "timeframe": tf, "window_from": LAST, "window_till": LAST} for tf in ("1d", "1h")
    ]
    queries = required_history(segments)
    assert len(queries) == 2
    assert {q["secid"] for q in queries} == {PAIR["near"], PAIR["far"]}
    assert all((q["from"], q["till"]) == (FIRST, LAST) for q in queries)
    assert all(q["folder"] == universe.pair_history_folder(PAIR["pair_id"]) for q in queries)
    assert required_history([]) == []


def test_publishes_history_and_requirements_without_mutating_legacy_cache(tmp_path, options):
    calls = []
    report = _refresh(tmp_path, options, calls)
    assert report["applied"], report
    assert len(_history_reports(report)) == 2
    assert all(r["obtained"] for r in _history_reports(report))
    assert (tmp_path / HISTORY_REQUIREMENTS).is_file()
    assert not list((tmp_path / "data/carry-history-cache").glob("*.json"))
    validate_required_history(tmp_path)
    reader = MartReader(tmp_path)
    pages = reader.history_pages()
    assert len(pages) == 2
    assert all(p["page"].startswith("data/carry-history-cache/") for p in pages)
    assert all(p["cursor_total"] == 2 for p in pages)
    before = file_snapshot(tmp_path)
    assert _refresh(tmp_path, options, [])["unchanged"]
    assert before == file_snapshot(tmp_path)


def test_missing_instrument_blocks_all_apply_then_retry_only_missing(tmp_path, options):
    first = _refresh(tmp_path, options, [], fail=PAIR["near"])
    assert first["status"] == "failed"
    assert not (tmp_path / HISTORY_REQUIREMENTS).exists()
    assert not (tmp_path / "data/w1/candles").exists()
    calls = []
    assert _refresh(tmp_path, options, calls)["applied"]
    assert len(calls) == 1
    assert PAIR["near"] in calls[0]


@pytest.mark.parametrize("kwargs", [{"total": 101}, {"total": 0}, {"missing_field": True}])
def test_incomplete_empty_or_missing_funding_field_blocks_apply(tmp_path, options, kwargs):
    before = file_snapshot(tmp_path)
    report = _refresh(tmp_path, options, [], **kwargs)
    assert report["status"] == "failed", report
    assert before == file_snapshot(tmp_path)


def test_null_supported_rate_blocks_publication_but_published_zero_passes(tmp_path, options):
    report = _refresh(tmp_path, options, [], rate=None)
    assert report["status"] == "failed"
    assert not (tmp_path / "data/mart").exists()
    report = _refresh(tmp_path, options, [], rate=0.0)
    assert report["applied"], report
    reader = MartReader(tmp_path)
    near_page = next(p for p in reader.history_pages() if PAIR["near"] in p["page"])
    assert [r["SWAPRATE"] for r in reader.history_rows(near_page["page"])] == [0.0, 0.0]


def test_publication_failure_preserves_all_serving_files(tmp_path, options, monkeypatch):
    assert _refresh(tmp_path, options, [])["applied"]
    before = file_snapshot(tmp_path)
    # A changed explicit query forces new isolated history intake.
    monkeypatch.setitem(universe.HISTORY_WINDOWS, PAIR["pair_id"], (FIRST, "2026-06-03"))

    def fail(*_args):
        raise OSError("atomic exchange unavailable")

    monkeypatch.setattr(refresh_publication, "exchange_directories", fail)
    report = _refresh(tmp_path, options, [])
    assert not report["applied"]
    assert before == file_snapshot(tmp_path)


def test_final_barrier_rejects_tampered_required_page(tmp_path, options):
    assert _refresh(tmp_path, options, [])["applied"]
    next((tmp_path / HISTORY_GENERATION).rglob("*.json")).unlink()
    with pytest.raises(ValueError, match="missing or unverified"):
        validate_required_history(tmp_path)


def test_corrupt_cached_cursor_is_refetched_in_same_attempt(tmp_path, options):
    folder = tmp_path / "data/carry-history-cache"
    name = f"{PAIR['near']}-{FIRST}-{LAST}-0.json"
    (folder / name).write_text('{"payload": {}}')
    assert _refresh(tmp_path, options, [])["applied"]


def test_cancel_during_history_never_applies(tmp_path, options):
    def cancel_transport(*_args, **_kwargs):
        raise ConnectionAbortedError("cancelled")

    with pytest.raises(ConnectionAbortedError):
        prepare_history(
            tmp_path,
            tmp_path / "staging",
            [PAIR],
            cancel_transport,
            lambda: None,
            lambda _: "invalid_data",
        )
    assert not (tmp_path / HISTORY_REQUIREMENTS).exists()


def test_offline_refresh_cannot_fetch(tmp_path, options, monkeypatch):
    monkeypatch.setenv("MOEX_OFFLINE_ONLY", "1")
    calls = []
    assert _refresh(tmp_path, options, calls)["status"] == "offline_disabled"
    assert calls == []


def test_excluded_pairs_do_not_trigger_history_intake(tmp_path, options):
    calls = []
    report = _refresh(tmp_path, replace(options, trading_days=set()), calls)
    assert report["applied"]
    assert _history_reports(report) == []
    assert calls == []


def test_required_inventory_cannot_be_silently_reduced(tmp_path, options):
    assert _refresh(tmp_path, options, [])["applied"]
    path = tmp_path / HISTORY_REQUIREMENTS
    document = json.loads(path.read_bytes())
    expected = document["queries"]
    document["queries"] = []
    path.write_text(json.dumps(document))
    with pytest.raises(ValueError, match="differs from refresh plan"):
        validate_required_history(tmp_path, expected)
    path.unlink()
    with pytest.raises(ValueError, match="inventory missing"):
        validate_required_history(tmp_path, expected)


def test_verified_legacy_history_is_reused_and_promoted(tmp_path, options):
    calls = []
    opener = _transport(calls)
    for secid in (PAIR["near"], PAIR["far"]):
        iss_http.fetch_history(
            secid,
            FIRST,
            LAST,
            cache_dir=tmp_path / "data/carry-history-cache",
            delay_seconds=0,
            opener=lambda url, **kw: opener(Request(url), **kw),
        )
    calls.clear()
    assert _refresh(tmp_path, options, calls)["applied"]
    assert len(calls) == 2
    assert all("/candles." in url for url in calls)


def test_no_source_row_is_not_fabricated(tmp_path, options, monkeypatch):
    monkeypatch.setitem(universe.HISTORY_WINDOWS, PAIR["pair_id"], (FIRST, "2026-06-03"))
    # The source reports exactly two rows for a three-day requested interval.
    assert _refresh(tmp_path, options, [])["applied"]
    reader = MartReader(tmp_path)
    for page in reader.history_pages():
        assert [r["TRADEDATE"] for r in reader.history_rows(page["page"])] == [FIRST, LAST]


def test_equivalent_calendar_query_is_published_as_a_view_not_fake_raw_page(
    tmp_path, options, monkeypatch
):
    from moex_spread_lab.data.lake.history_reuse import read_views
    from moex_spread_lab.data.lake.mart_history_views import read_mart_history_view

    monkeypatch.setitem(universe.HISTORY_WINDOWS, PAIR["pair_id"], ("2026-01-01", "2026-10-27"))
    path = tmp_path / "data/w1/current-intake.json"
    document = json.loads(path.read_bytes())
    for term in document["instruments"]:
        if term["secid"] == PAIR["far"]:
            term.update(
                {
                    "first_trade": FIRST,
                    "expiry": LAST,
                    "source_vintage": "exact_description",
                    "source": {
                        "url": f"https://iss.moex.com/iss/securities/{PAIR['far']}.json",
                        "raw_response_sha256": "b" * 64,
                    },
                }
            )
    path.write_text(json.dumps(document))
    fields = ("TRADEDATE", "SECID", "SETTLEPRICE", "VOLUME")
    name = f"{PAIR['far']}-2026-05-01-2026-06-30-0.json"
    page = {
        "url": iss_http.history_url(PAIR["far"], "2026-05-01", "2026-06-30", 0, fields),
        "cached_at": "2026-11-29T12:00:00+00:00",
        "raw_response_sha256": "a" * 64,
        "payload": {
            "history": {
                "columns": fields,
                "data": [[FIRST, PAIR["far"], 100, 0], [LAST, PAIR["far"], 101, 0]],
            },
            "history.cursor": {"columns": ["INDEX", "TOTAL"], "data": [[0, 2]]},
        },
    }
    source = tmp_path / "data/spread-history-cache" / name
    source.write_text(json.dumps(page))
    original = source.read_bytes()
    calls = []
    report = _refresh(tmp_path, options, calls)
    assert report["applied"], report
    assert not any("/iss/history/" in url and PAIR["far"] in url for url in calls)
    views = read_views(tmp_path)
    assert len(views) == 1
    assert (
        next(r for r in _history_reports(report) if not r["funding"])["equivalent_source"]
        == views[0]
    )
    assert source.read_bytes() == original
    assert (tmp_path / HISTORY_GENERATION / "spread-history-cache" / name).read_bytes() == original
    assert not list(
        (tmp_path / HISTORY_GENERATION / "carry-history-cache").glob(f"{PAIR['far']}-*.json")
    )
    validate_required_history(tmp_path)
    rows, hashes = read_mart_history_view(MartReader(tmp_path), views[0])
    assert [r["SETTLEPRICE"] for r in rows] == [100, 101]
    assert hashes == ["a" * 64]
    assert all("SWAPRATE" not in r for r in rows)
    assert _refresh(tmp_path, options, [])["unchanged"]


def test_old_fx_null_is_retained_but_modern_null_is_not_supported():
    from moex_spread_lab.data.lake.history_refresh import _validate_rows

    query = {"secid": "CNYRUBF", "from": "2022-12-02", "till": "2022-12-06", "funding": True}
    rows = [
        {"SECID": "CNYRUBF", "TRADEDATE": "2022-12-02", "SETTLEPRICE": 10, "SWAPRATE": None},
        {"SECID": "CNYRUBF", "TRADEDATE": "2022-12-05", "SETTLEPRICE": 10, "SWAPRATE": 0},
    ]
    _validate_rows({"rows": rows}, query)
    assert rows[0]["SWAPRATE"] is None
    rows[1]["SWAPRATE"] = None
    with pytest.raises(ValueError, match="supported funding"):
        _validate_rows({"rows": rows}, query)


def test_manual_plan_reports_support_exclusion_without_relabelling_source_windows(
    tmp_path, monkeypatch
):
    from moex_spread_lab.data.lake import refresh_orchestrator

    pair = {"pair_id": "CNYRUBF/CRU3", "near": "CNYRUBF", "far": "CRU3"}
    monkeypatch.setattr(refresh_orchestrator, "load_contracts", lambda _: {})
    monkeypatch.setattr(
        refresh_orchestrator, "pair_window", lambda *a: ("2022-11-02", "2023-09-21", "2023-09-21")
    )
    plan = refresh_orchestrator.required_inputs(tmp_path, registry=(pair,), timeframes=("1d",))
    assert plan["required"][0]["window_from"] == "2022-11-02"
    exclusion = plan["excluded_history_support"][0]
    assert exclusion["effective_from"] == "2022-12-05"
    assert exclusion["reason_code"] == "historical_fx_swap_unsupported"
    assert "excluded_dates" not in exclusion  # No invented session count from endpoints.


def test_wholly_unsupported_pair_does_not_require_funding_history():
    old = {**PAIR, "window_from": "2022-04-26", "window_till": "2022-09-15"}
    assert required_history([old]) == []
    crossing = {**old, "window_till": "2022-12-15"}
    assert len(required_history([crossing])) == 2
