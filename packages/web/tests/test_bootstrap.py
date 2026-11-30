"""Bootstrap reads a coherent verified generation, never a raw-input fallback."""

import json
import sys
from pathlib import Path

import pytest

from moex_spread_lab.core.w0 import W0Error
from moex_spread_lab.data.lake.inputs_manifest import coverage_health, manifest_path
from moex_spread_lab.data.lake.refresh_publication import publish_mart
from moex_spread_lab.strategies.pair_screener import ScreenerInputs
from moex_spread_lab.web.routes_proof import bootstrap_payload
from moex_spread_lab.web.server import ScreenerStore

_REPO = Path(__file__).resolve().parents[3]


def test_bootstrap_binds_validated_mart_and_rejects_changed_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for path in (_REPO / "packages/proof/tests", _REPO / "tests"):
        if str(path) not in sys.path:
            monkeypatch.syspath_prepend(str(path))
    from test_mart_proof_parity import _prepare_mart_eligible_workspace, _unlink_legacy_sources

    monkeypatch.setenv("MOEX_OFFLINE_ONLY", "1")
    _prepare_mart_eligible_workspace(tmp_path)
    publish_mart(tmp_path)
    expected_coverage = coverage_health(tmp_path)
    store = ScreenerStore(ScreenerInputs(tmp_path))
    try:
        result = bootstrap_payload(store)
        assert result["coverage"] == expected_coverage
        assert result["dataset_epoch"] == result["catalog"]["dataset_epoch"]
        assert result["settings"]["timeframe"] == result["strategies"]["timeframe"]
        _unlink_legacy_sources(tmp_path)
        assert bootstrap_payload(store)["coverage"] == expected_coverage
        path = manifest_path(tmp_path)
        manifest = json.loads(path.read_text())
        manifest["generated_at"] = "tampered"
        path.write_text(json.dumps(manifest))
        with pytest.raises(W0Error, match="manifest"):
            bootstrap_payload(store)
        path.unlink()
        with pytest.raises(W0Error, match="manifest"):
            bootstrap_payload(store)
    finally:
        store.close()


def test_bootstrap_requires_mart(tmp_path: Path) -> None:
    store = ScreenerStore(ScreenerInputs(tmp_path))
    try:
        with pytest.raises(W0Error, match="Data Mart"):
            bootstrap_payload(store)
    finally:
        store.close()


def test_bootstrap_rejects_a_tampered_cached_mart_table(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os

    for path in (_REPO / "packages/proof/tests", _REPO / "tests"):
        if str(path) not in sys.path:
            monkeypatch.syspath_prepend(str(path))
    from moex_spread_lab.data.lake.bar_types import DataLakeError
    from test_mart_proof_parity import _prepare_mart_eligible_workspace

    monkeypatch.setenv("MOEX_OFFLINE_ONLY", "1")
    _prepare_mart_eligible_workspace(tmp_path)
    publish_mart(tmp_path)
    store = ScreenerStore(ScreenerInputs(tmp_path))
    try:
        bootstrap_payload(store)
        table = tmp_path / "data/mart/benchmark.parquet"
        stat = table.stat()
        content = bytearray(table.read_bytes())
        content[len(content) // 2] ^= 1
        table.write_bytes(content)
        os.utime(table, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        with pytest.raises(DataLakeError, match="invalid mart table hash"):
            bootstrap_payload(store)
    finally:
        store.close()
