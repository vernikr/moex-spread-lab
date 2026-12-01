"""Only same-instrument, fully retrieved, demonstrably covering history may be reused."""

import json

import pytest

from moex_spread_lab.data.iss.iss_http import history_url
from moex_spread_lab.data.lake.history_reuse import find_equivalent_history, validate_view

FIELDS = ["TRADEDATE", "SECID", "SETTLEPRICE", "VOLUME"]


def source_fixture(
    root, *, source_first="2023-01-01", source_last="2025-12-31", fields=None, total=2
):
    fields = fields or FIELDS
    directory = root / "data/spread-history-cache"
    directory.mkdir(parents=True, exist_ok=True)
    rows = [
        dict(zip(FIELDS, [day, "FAR", 100 + i, 0], strict=True))
        for i, day in enumerate(("2023-09-08", "2025-03-20"))
    ]
    payload = {
        "url": history_url("FAR", source_first, source_last, 0, tuple(fields)),
        "cached_at": "2026-11-29T12:00:00+00:00",
        "raw_response_sha256": "a" * 64,
        "payload": {
            "history": {"columns": fields, "data": [[row.get(f) for f in fields] for row in rows]},
            "history.cursor": {"columns": ["INDEX", "TOTAL"], "data": [[0, total]]},
        },
    }
    path = directory / f"FAR-{source_first}-{source_last}-0.json"
    path.write_text(json.dumps(payload))
    term = {
        "secid": "FAR",
        "first_trade": "2023-09-08",
        "expiry": "2025-03-20",
        "source_vintage": "exact_description_with_current_tick_fallback",
        "source": {
            "url": "https://iss.moex.com/iss/securities/FAR.json",
            "raw_response_sha256": "b" * 64,
        },
    }
    intake = root / "data/w1/current-intake.json"
    intake.parent.mkdir(parents=True, exist_ok=True)
    intake.write_text(json.dumps({"instruments": [term]}))
    target = {
        "folder": "carry-screen-history-cache",
        "secid": "FAR",
        "from": "2022-04-26",
        "till": "2026-10-27",
        "funding": False,
    }
    return target, path, intake


def test_lifetime_proof_reuses_original_pages_without_relabelling(tmp_path):
    target, path, _ = source_fixture(tmp_path)
    original = path.read_bytes()
    result, view, files = find_equivalent_history(tmp_path, target)
    assert result["row_count"] == 2
    assert view["source"]["from"] == "2023-01-01"
    assert view["instrument_life"]["first_trade"] == "2023-09-08"
    assert list(files) == [f"data/w1/history/spread-history-cache/{path.name}"]
    assert list(files.values()) == [original]
    assert path.read_bytes() == original
    assert "SWAPRATE" not in result["rows"][0]


def test_covering_source_does_not_require_lifetime_assumption(tmp_path):
    target, _, intake = source_fixture(
        tmp_path, source_first="2022-01-01", source_last="2026-11-01"
    )
    intake.unlink()
    _, view, _ = find_equivalent_history(tmp_path, target)
    assert view["instrument_life"] is None


@pytest.mark.parametrize(
    "change",
    [
        "no_description",
        "untrusted_description",
        "starts_too_late",
        "ends_too_early",
        "wrong_instrument",
        "missing_field",
        "incomplete",
        "stale",
    ],
)
def test_unproven_source_is_not_reused(tmp_path, change):
    target, path, intake = source_fixture(tmp_path)
    document = json.loads(intake.read_bytes())
    source = json.loads(path.read_bytes())
    if change == "no_description":
        intake.unlink()
    elif change == "untrusted_description":
        document["instruments"][0]["source_vintage"] = "fixture"
        intake.write_text(json.dumps(document))
    elif change == "starts_too_late":
        document["instruments"][0]["first_trade"] = "2022-01-01"
        intake.write_text(json.dumps(document))
    elif change == "ends_too_early":
        document["instruments"][0]["expiry"] = "2026-01-01"
        intake.write_text(json.dumps(document))
    elif change == "wrong_instrument":
        source["payload"]["history"]["data"][0][1] = "OTHER"
    elif change == "missing_field":
        target["funding"] = True
    elif change == "incomplete":
        source["payload"]["history.cursor"]["data"][0][1] = 101
    elif change == "stale":
        source["cached_at"] = "2023-01-01T00:00:00+00:00"
    path.write_text(json.dumps(source))
    assert find_equivalent_history(tmp_path, target) is None


def test_source_change_invalidates_bound_view(tmp_path):
    target, path, _ = source_fixture(tmp_path)
    _, view, _ = find_equivalent_history(tmp_path, target)
    source = json.loads(path.read_bytes())
    source["payload"]["history"]["data"][0][2] += 1
    path.write_text(json.dumps(source))
    with pytest.raises(ValueError, match="checksum"):
        validate_view(tmp_path, view)


def test_missing_later_full_page_is_not_equivalent_history(tmp_path):
    target, path, _ = source_fixture(tmp_path)
    page = json.loads(path.read_bytes())
    page["payload"]["history"]["data"] = page["payload"]["history"]["data"][:1] * 100
    page["payload"]["history.cursor"]["data"][0][1] = 101
    path.write_text(json.dumps(page))
    assert find_equivalent_history(tmp_path, target) is None


def test_different_instrument_file_is_never_a_donor(tmp_path):
    target, path, _ = source_fixture(tmp_path)
    path.rename(path.with_name(path.name.replace("FAR-", "OTHER-")))
    assert find_equivalent_history(tmp_path, target) is None


def test_missing_raw_identity_cannot_prove_reuse(tmp_path):
    target, path, _ = source_fixture(tmp_path)
    page = json.loads(path.read_bytes())
    page.pop("raw_response_sha256")
    path.write_text(json.dumps(page))
    assert find_equivalent_history(tmp_path, target) is None


def test_duplicate_view_targets_fail_closed(tmp_path):
    from moex_spread_lab.data.lake.history_reuse import VIEWS_PATH, read_views

    target, _, _ = source_fixture(tmp_path)
    _, view, _ = find_equivalent_history(tmp_path, target)
    (tmp_path / VIEWS_PATH).write_text(
        json.dumps({"schema_version": "msl.history-views.v1", "views": [view, view]})
    )
    with pytest.raises(ValueError, match="duplicate"):
        read_views(tmp_path)


def test_malformed_source_candidate_falls_back_instead_of_crashing(tmp_path):
    target, path, _ = source_fixture(tmp_path)
    path.write_text("[]")
    assert find_equivalent_history(tmp_path, target) is None
