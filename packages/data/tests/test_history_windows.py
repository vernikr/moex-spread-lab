"""#459: the static history end is not a ceiling; offline readers use published windows."""

from __future__ import annotations

import json
from dataclasses import replace

import pytest

from mart_test_fixtures import add_mart_support
from moex_spread_lab.core.w0 import canonical_bytes
from moex_spread_lab.data import universe
from moex_spread_lab.data.iss import iss_http
from moex_spread_lab.data.lake import history_windows, refresh_orchestrator
from moex_spread_lab.data.lake.bar_types import DataLakeError
from moex_spread_lab.data.lake.history_refresh import (
    HISTORY_REQUIREMENTS,
    required_history,
    validate_required_history,
)
from moex_spread_lab.data.lake.inputs_manifest import pair_window
from moex_spread_lab.data.lake.mart_reader import MartReader
from moex_spread_lab.data.lake.refresh_orchestrator import RefreshOptions, required_inputs
from test_required_funding_refresh import FIRST, LAST, PAIR, _refresh

ACTIVE = "CNYRUBF/CRZ6"
EXPIRED = "CNYRUBF/CRH6"
STATIC_TILL = universe.PERPETUAL_HISTORY_TILL


@pytest.fixture
def options(tmp_path, monkeypatch):
    monkeypatch.delenv("MOEX_OFFLINE_ONLY", raising=False)
    monkeypatch.setitem(universe.HISTORY_WINDOWS, PAIR["pair_id"], (FIRST, LAST))
    monkeypatch.setattr(iss_http.time, "sleep", lambda _: None)
    add_mart_support(tmp_path, (PAIR["near"], PAIR["far"]))
    return RefreshOptions(registry=(PAIR,), timeframes=("1d",), sleep_fn=lambda _: None, as_of=LAST)


def _pair(pair_id: str) -> dict[str, str]:
    return next(p for p in universe.PAIRS if p["pair_id"] == pair_id)


def _contracts(**expiries: str) -> dict[str, dict[str, str]]:
    return {secid: {"secid": secid, "expiry": expiry} for secid, expiry in expiries.items()}


def _segment(pair_id: str, instruments, as_of: str) -> dict[str, str | None]:
    start, till, expiry = pair_window(_pair(pair_id), instruments, as_of)
    return {**_pair(pair_id), "window_from": start, "window_till": till, "expiry": expiry}


@pytest.mark.parametrize(
    ("pair_id", "expiry", "as_of", "till"),
    [
        (ACTIVE, "2026-12-17", "2026-12-04", "2026-12-04"),  # active: up to the horizon
        (ACTIVE, "2026-12-17", "2027-01-15", "2026-12-17"),  # frozen at expiry afterwards
        (ACTIVE, "2026-12-17", "2026-06-01", STATIC_TILL),  # never below the static end
        (EXPIRED, "2026-03-19", "2026-12-04", STATIC_TILL),  # expired: identity unchanged
    ],
)
def test_planned_window_grows_with_the_horizon_until_expiry(pair_id, expiry, as_of, till):
    far = _pair(pair_id)["far"]
    segment = _segment(pair_id, _contracts(**{far: expiry}), as_of)
    start = universe.HISTORY_WINDOWS[pair_id][0]
    assert history_windows.planned_windows([segment]) == {pair_id: (start, till)}
    assert {(q["from"], q["till"]) for q in required_history([segment])} == {(start, till)}


def test_unknown_expiry_keeps_the_static_ceiling():
    """Without a contract-book expiry nothing bounds the pair, so the window stays fixed."""
    segment = _segment(ACTIVE, {}, "2026-12-04")
    assert segment["window_till"] == STATIC_TILL
    assert history_windows.planned_windows([segment])[ACTIVE][1] == STATIC_TILL


def test_active_pair_coverage_includes_sessions_after_the_old_cutoff():
    instruments = _contracts(CRZ6="2026-12-17")
    _, till, expiry = pair_window(_pair(ACTIVE), instruments, "2026-12-04")
    assert (till, expiry) == ("2026-12-04", "2026-12-17") and till > STATIC_TILL
    # An expired pair keeps its deterministic expiry bound, whatever the horizon.
    for as_of in ("2026-12-04", "2027-06-01"):
        assert pair_window(_pair(EXPIRED), _contracts(CRH6="2026-03-19"), as_of)[1] == "2026-03-19"


def test_published_windows_are_validated_against_their_queries(tmp_path):
    first = universe.HISTORY_WINDOWS[ACTIVE][0]
    folder = universe.pair_history_folder(ACTIVE)
    query = {"folder": folder, "secid": "CNYRUBF", "from": first, "till": "2026-12-04"}
    path = tmp_path / HISTORY_REQUIREMENTS
    path.parent.mkdir(parents=True)

    assert history_windows.history_window(tmp_path, ACTIVE) == universe.HISTORY_WINDOWS[ACTIVE]
    document = {"schema_version": history_windows.REQUIREMENTS_SCHEMA, "queries": [query]}
    path.write_bytes(canonical_bytes(document))  # a pre-#459 generation: static fallback
    assert history_windows.history_window(tmp_path, ACTIVE) == universe.HISTORY_WINDOWS[ACTIVE]

    path.write_bytes(canonical_bytes({**document, "windows": {ACTIVE: [first, "2026-12-04"]}}))
    assert history_windows.history_window(tmp_path, ACTIVE) == (first, "2026-12-04")
    assert history_windows.history_window(tmp_path, EXPIRED) == universe.HISTORY_WINDOWS[EXPIRED]

    for bad in ([first, "2026-12-05"], [first, "2026-01-01"], ["2020-01-01", "2026-12-04"]):
        path.write_bytes(canonical_bytes({**document, "windows": {ACTIVE: bad}}))
        with pytest.raises(DataLakeError):
            history_windows.history_window(tmp_path, ACTIVE)


def test_refresh_publishes_post_cutoff_window_and_readers_follow_it(tmp_path, options, monkeypatch):
    """A later horizon extends the active query; the published window drives readers."""
    later = "2026-06-03"
    # The plan's contract book knows the far expiry; the leg is still trading.
    expiry = {PAIR["far"]: {"secid": PAIR["far"], "expiry": "2026-12-17"}}
    monkeypatch.setattr(refresh_orchestrator, "load_contracts", lambda _root: expiry)
    report = _refresh(tmp_path, replace(options, as_of=later), [])
    assert report["applied"], report
    document = json.loads((tmp_path / HISTORY_REQUIREMENTS).read_bytes())
    assert document["windows"] == {PAIR["pair_id"]: [FIRST, later]}
    assert {q["till"] for q in document["queries"]} == {later}
    validate_required_history(tmp_path)

    assert history_windows.history_window(tmp_path, PAIR["pair_id"]) == (FIRST, later)
    pages = [page["page"] for page in MartReader(tmp_path).history_pages()]
    assert len(pages) == 2 and all(f"-{FIRST}-{later}-0.json" in page for page in pages)

    # The plan is a pure function of the explicit horizon: no wall clock offline.
    plan = required_inputs(tmp_path, registry=(PAIR,), timeframes=("1d",), as_of=later)
    assert required_history(plan["required"]) == document["queries"]


@pytest.mark.parametrize("value", [None, [], "bad", {}, {"schema_version": "obsolete"}])
@pytest.mark.parametrize("reader", [history_windows.published_windows, validate_required_history])
def test_history_readers_reject_invalid_document_schema(tmp_path, value, reader):
    path = tmp_path / HISTORY_REQUIREMENTS
    path.parent.mkdir(parents=True)
    path.write_bytes(canonical_bytes(value))
    with pytest.raises(DataLakeError, match=r"^invalid history requirements$"):
        reader(tmp_path)


@pytest.mark.parametrize("encoding", ["utf-8-sig", "utf-16", "utf-32"])
def test_history_readers_preserve_json_byte_encodings(tmp_path, encoding):
    path = tmp_path / HISTORY_REQUIREMENTS
    path.parent.mkdir(parents=True)
    document = {"schema_version": history_windows.REQUIREMENTS_SCHEMA, "queries": []}
    path.write_bytes(json.dumps(document).encode(encoding))
    assert history_windows.published_windows(tmp_path) == {}
    validate_required_history(tmp_path, expected=[])
