"""Proof consumers retain the original response lineage through an equivalent query view."""

import json
import shutil

import pytest

from moex_spread_lab.core.w0 import canonical_bytes, sha256_bytes
from moex_spread_lab.data.lake.history_refresh import HISTORY_REQUIREMENTS
from moex_spread_lab.data.lake.history_reuse import VIEWS_PATH, find_equivalent_history
from moex_spread_lab.data.lake.inputs_manifest import build_inputs_manifest
from moex_spread_lab.data.lake.refresh_publication import publish_mart
from moex_spread_lab.strategies.mart_sources import (
    mart_fetch_history,
    mart_history_batch,
    mart_input_hashes,
)
from test_history_reuse import source_fixture
from test_mart_builder import _fixture


@pytest.fixture
def workspace(tmp_path):
    _fixture(tmp_path)
    path = tmp_path / "data/w1/current-intake.json"
    existing = json.loads(path.read_bytes())["instruments"]
    target, _, _ = source_fixture(tmp_path)
    for candle in (tmp_path / "data/w1/candles").glob("*.json"):
        candle.write_bytes(candle.read_bytes().replace(b"2026-01", b"2025-01"))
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


def test_consumer_lineage_mutation_does_not_poison_shared_reader(workspace):
    root, target, view = workspace
    directory = root / "data" / target["folder"]
    args = (root, directory, target["secid"], target["from"], target["till"])
    first = mart_fetch_history(*args)
    assert first is not None
    expected_rows = first["rows"]
    first["source"]["equivalent_query"]["target"]["secid"] = "MUTATED"
    first["source"]["equivalent_query"]["pages"].clear()

    second = mart_fetch_history(*args)
    assert second is not None
    assert second["rows"] == expected_rows
    assert second["source"]["equivalent_query"] == view


def test_reader_history_views_are_detached_and_lookup_keeps_first_match(workspace):
    from moex_spread_lab.data.lake.mart_reader import MartReader

    root, target, view = workspace
    reader = MartReader(root)
    assert not hasattr(reader, "manifest")
    query = {k: target[k] for k in ("folder", "secid", "from", "till")}

    views = reader.history_views()
    assert views == [view]
    views[0]["target"]["secid"] = "MUTATED"
    views[0]["pages"].clear()
    assert reader.history_views() == [view]

    found = reader.history_view_for(query)
    assert found == view
    assert found is not None
    found["source"]["secid"] = "MUTATED"
    found["pages"][0]["sha256"] = "0" * 64
    assert reader.history_view_for(query) == view
    assert reader.history_view_for({**query, "secid": "OTHER"}) is None

    dup_dir = root / "data/mart-dup"
    shutil.copytree(root / "data/mart", dup_dir)
    manifest_path = dup_dir / "mart-manifest.json"
    manifest = json.loads(manifest_path.read_text())
    later = {**view, "target": dict(view["target"]), "pages": []}
    manifest["history_views"] = [view, later]
    manifest.pop("mart_sha256")
    manifest["mart_sha256"] = sha256_bytes(canonical_bytes(manifest))
    manifest_path.write_text(json.dumps(manifest))
    assert MartReader(root, dup_dir).history_view_for(query) == view


def test_consumer_input_hashes_match_signed_generation(workspace):
    root, _, _ = workspace
    manifest = json.loads((root / "data/mart/mart-manifest.json").read_text())
    contracts = manifest["contract_input_sha256"]
    assert mart_input_hashes(root) == {
        "benchmark_sha256": manifest["benchmark_input_sha256"],
        "contracts_sha256": contracts["data/w1/current-intake.json"],
        "historical_contracts_sha256": contracts.get("data/w1/historical-contracts.json"),
    }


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


def test_availability_recognizes_only_the_verified_view_entry(workspace):
    from moex_spread_lab.strategies.mart_sources import mart_file_available

    root, target, _ = workspace
    directory = root / "data" / target["folder"]
    name = f"{target['secid']}-{target['from']}-{target['till']}-0.json"
    entry = directory / name
    assert not entry.exists()
    assert mart_file_available(root, entry) is True
    for other in (
        directory / name.replace("FAR-", "OTHER-"),
        directory / name.replace(target["from"], "2022-04-25"),
        directory / name.replace(target["till"], "2026-10-28"),
        directory / name.replace("-0.json", "-100.json"),
        root / "data/carry-history-cache" / name,
        root.parent / name,
    ):
        assert mart_file_available(root, other) is False


def test_status_preflight_accepts_a_readable_equivalent_query(workspace):
    from types import SimpleNamespace

    from moex_spread_lab.strategies.funding_carry.proof_funding import ProofFunding

    root, target, _ = workspace
    entry = (
        root
        / "data"
        / target["folder"]
        / (f"{target['secid']}-{target['from']}-{target['till']}-0.json")
    )

    # Isolate source presence: economic evidence remains a separate mandatory gate.
    class Funding(ProofFunding):
        def _verify_perpetual_funding(self, pair, funding_files, reasons, through):
            reasons["mean_reversion"] = "missing published rate"

    funding = Funding(SimpleNamespace(root=root))
    available, reasons = funding.statuses(
        {"family": "perpetual_quarterly_same_asset"}, [entry], [entry]
    )
    assert available == {"mean_reversion": False, "funding_only": True}
    assert reasons == {"mean_reversion": "missing published rate"}


def test_availability_rechecks_bound_source_evidence(workspace, monkeypatch):
    from moex_spread_lab.strategies.mart_sources import active_mart_index, mart_file_available

    root, target, view = workspace
    index = active_mart_index(root)
    records = index.reader.history_pages()
    records[:] = [r for r in records if r["page"] != view["pages"][0]["path"]]
    monkeypatch.setattr(index.reader, "history_pages", lambda: records)
    entry = (
        root
        / "data"
        / target["folder"]
        / (f"{target['secid']}-{target['from']}-{target['till']}-0.json")
    )
    with pytest.raises(ValueError, match="invalid"):
        mart_file_available(root, entry)
