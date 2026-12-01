"""Proof consumers retain the original response lineage through an equivalent query view."""

import json

import pytest

from moex_spread_lab.data.lake.history_refresh import HISTORY_REQUIREMENTS
from moex_spread_lab.data.lake.history_reuse import VIEWS_PATH, find_equivalent_history
from moex_spread_lab.data.lake.inputs_manifest import build_inputs_manifest
from moex_spread_lab.data.lake.refresh_publication import publish_mart
from moex_spread_lab.strategies.mart_sources import mart_fetch_history, mart_history_batch
from test_history_reuse import source_fixture
from test_mart_builder import _fixture


@pytest.fixture
def workspace(tmp_path):
    _fixture(tmp_path)
    path = tmp_path / "data/w1/current-intake.json"
    existing = json.loads(path.read_bytes())["instruments"]
    target, _, _ = source_fixture(tmp_path)
    term = json.loads(path.read_bytes())["instruments"][0]
    merged = [{**t, **term} if t["secid"] == "FAR" else t for t in existing]
    path.write_text(json.dumps({"instruments": merged}))
    manifest = build_inputs_manifest(
        tmp_path,
        registry=[{"pair_id": "NEAR/FAR", "near": "NEAR", "far": "FAR"}],
        timeframes=["1d"],
        as_of="2026-01-02",
    )
    (tmp_path / "data/w1/inputs-manifest.json").write_text(json.dumps(manifest))
    _, view, _ = find_equivalent_history(tmp_path, target)
    (tmp_path / VIEWS_PATH).write_text(
        json.dumps({"schema_version": "msl.history-views.v1", "views": [view]})
    )
    (tmp_path / HISTORY_REQUIREMENTS).write_text(
        json.dumps({"schema_version": "msl.history-requirements.v1", "queries": [target]})
    )
    publish_mart(tmp_path)
    return tmp_path, target, view


def test_individual_and_batch_consume_original_pages_with_lineage(workspace):
    root, target, view = workspace
    directory = root / "data" / target["folder"]
    result = mart_fetch_history(root, directory, target["secid"], target["from"], target["till"])
    assert result["row_count"] == 2
    assert [row["SETTLEPRICE"] for row in result["rows"]] == [100, 101]
    assert all("SWAPRATE" not in row for row in result["rows"])
    assert result["source"]["equivalent_query"] == view
    assert result["source"]["raw_response_sha256"] == ["a" * 64]
    assert result["page_cache"][0]["page"].startswith("data/spread-history-cache/")
    with mart_history_batch(root) as read:
        assert read(directory, target["secid"], target["from"], target["till"]) == result


def test_raw_corruption_blocks_rebuild_not_the_pinned_verified_generation(workspace):
    root, target, view = workspace
    manifest_path = root / "data/mart/mart-manifest.json"
    before = manifest_path.read_bytes()
    source_path = root / "data/w1/history" / view["pages"][0]["path"].removeprefix("data/")
    document = json.loads(source_path.read_bytes())
    document["payload"]["history"]["data"][0][2] += 1
    source_path.write_text(json.dumps(document))
    with pytest.raises(ValueError, match="checksum"):
        publish_mart(root)
    assert manifest_path.read_bytes() == before
    assert (
        mart_fetch_history(
            root, root / "data" / target["folder"], target["secid"], target["from"], target["till"]
        )["rows"][0]["SETTLEPRICE"]
        == 100
    )


@pytest.mark.parametrize("change", ["missing", "checksum", "cursor", "total", "fields"])
def test_runtime_rechecks_the_bound_original_pages(workspace, monkeypatch, change):
    from moex_spread_lab.data.lake.mart_history_views import read_mart_history_view
    from moex_spread_lab.data.lake.mart_reader import MartReader

    root, _, view = workspace
    reader = MartReader(root)
    records = reader.history_pages()
    record = next(r for r in records if r["page"] == view["pages"][0]["path"])
    if change == "missing":
        records.remove(record)
    elif change == "checksum":
        record["sha256"] = "0" * 64
    elif change == "cursor":
        record["cursor_index"] = 100
    elif change == "total":
        record["cursor_total"] += 1
    elif change == "fields":
        record["columns"] = ["TRADEDATE", "SECID"]
    monkeypatch.setattr(reader, "history_pages", lambda: records)
    with pytest.raises(ValueError, match=r"invalid|incomplete"):
        read_mart_history_view(reader, view)
