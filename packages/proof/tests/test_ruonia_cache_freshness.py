"""RUONIA rates and provenance are immutable within a mart generation."""

import json
import os
from pathlib import Path
from typing import Any

import pytest

from moex_spread_lab.core.w0 import W0Error, sha256_file
from moex_spread_lab.data.lake.refresh_publication import publish_mart
from moex_spread_lab.proof import catalog_store, payload_tools
from moex_spread_lab.proof.calendar_adapter import calendar_provenance
from moex_spread_lab.proof.service import ProofService
from moex_spread_lab.strategies.calendar import calendar_spreads
from test_windows_catalog_store import _setup_published_workspace


def test_ruonia_changes_only_after_mart_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first_epoch = _setup_published_workspace(tmp_path)
    path = tmp_path / "data/benchmark-cache/CBR_RUONIA.json"
    service = ProofService(tmp_path)
    original = catalog_store._materialize_base_catalog
    builds: list[int] = []

    def count(*args: Any, **kwargs: Any) -> dict[str, Any]:
        builds.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(catalog_store, "_materialize_base_catalog", count)
    try:
        first = service.catalog()
        old = path.read_text()
        stamp = path.stat().st_mtime_ns
        initial = sha256_file(path)
        before = service.calendar_data._shared_metadata()["ruonia"]
        assert calendar_provenance(tmp_path, {"pair": "SRH3/SRM3"})["ruonia_sha256"] == initial
        changed = old.replace("15.0", "16.0")
        assert changed != old and len(changed) == len(old)
        path.write_text(changed)
        os.utime(path, ns=(stamp, stamp))
        assert service.catalog() == first
        assert service.calendar_data._shared_metadata()["ruonia"] == before
        assert calendar_provenance(tmp_path, {"pair": "SRH3/SRM3"})["ruonia_sha256"] == initial
        assert len(builds) == 1
        publish_mart(tmp_path)
        new = service.catalog()
        assert new["dataset_epoch"] != first_epoch
        assert service.calendar_data._shared_metadata()["ruonia"] != before
        assert len(builds) == 2
        artifact = json.loads((tmp_path / catalog_store.WINDOWS_CATALOG_REL).read_text())
        assert artifact["ruonia_sha256"] == sha256_file(path) != initial
        assert calendar_provenance(tmp_path, {"pair": "SRH3/SRM3"})["ruonia_sha256"] == sha256_file(
            path
        )
    finally:
        service.close()


def test_generation_change_during_catalog_build_cannot_publish(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_published_workspace(tmp_path)
    path = tmp_path / "data/benchmark-cache/CBR_RUONIA.json"
    original = payload_tools._build_catalog
    changed = False

    def build_and_publish(*args: Any, **kwargs: Any) -> dict[str, Any]:
        nonlocal changed
        result = original(*args, **kwargs)
        if not changed:
            path.write_text(path.read_text().replace("15.0", "16.0"))
            publish_mart(tmp_path)
            changed = True
        return result

    monkeypatch.setattr(payload_tools, "_build_catalog", build_and_publish)
    service = ProofService(tmp_path)
    try:
        with pytest.raises(W0Error, match="Data Mart changed"):
            service.catalog()
        assert not (tmp_path / catalog_store.WINDOWS_CATALOG_REL).exists()
    finally:
        service.close()


@pytest.mark.parametrize("asset", [None, "SR"])
def test_generation_change_during_history_load_cannot_cache_mixed_data(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, asset: str | None
) -> None:
    _setup_published_workspace(tmp_path)
    path = tmp_path / "data/benchmark-cache/CBR_RUONIA.json"
    original = calendar_spreads.fetch_inputs

    def fetch_then_publish(*args: Any, **kwargs: Any) -> Any:
        result = original(*args, **kwargs)
        path.write_text(path.read_text().replace("15.0", "16.0"))
        publish_mart(tmp_path)
        return result

    monkeypatch.setattr(calendar_spreads, "fetch_inputs", fetch_then_publish)
    data = calendar_spreads.CalendarData(tmp_path)
    with pytest.raises(W0Error, match="Data Mart changed"):
        data._load() if asset is None else data._load_asset(asset)
    assert data._loaded is None
    assert not data._loaded_assets


def test_catalog_refuses_published_generation_without_ruonia(tmp_path: Path) -> None:
    _setup_published_workspace(tmp_path)
    service = ProofService(tmp_path)
    try:
        service.catalog()
        (tmp_path / "data/benchmark-cache/CBR_RUONIA.json").unlink()
        publish_mart(tmp_path)
        with pytest.raises(W0Error, match="RUONIA is absent"):
            service.catalog()
    finally:
        service.close()


def test_calendar_rejects_old_mart_even_if_external_ruonia_exists(tmp_path: Path) -> None:
    from moex_spread_lab.core.w0 import canonical_bytes, sha256_bytes

    _setup_published_workspace(tmp_path)
    manifest_path = tmp_path / "data/mart/mart-manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["tables"].pop("ruonia.parquet")
    manifest.pop("ruonia_input_sha256")
    manifest.pop("mart_sha256")
    manifest["mart_sha256"] = sha256_bytes(canonical_bytes(manifest))
    (tmp_path / "data/mart/ruonia.parquet").unlink()
    manifest_path.write_text(json.dumps(manifest))
    service = ProofService(tmp_path)
    try:
        with pytest.raises(W0Error, match="mart lacks RUONIA snapshot"):
            service.catalog()
    finally:
        service.close()
