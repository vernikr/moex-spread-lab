"""RUONIA is outside the mart and must not be hidden by the mart catalog cache."""

import json
import os
from pathlib import Path
from typing import Any

import pytest

from moex_spread_lab.core.w0 import W0Error, sha256_file
from moex_spread_lab.proof import catalog_store, payload_tools
from moex_spread_lab.proof.calendar_adapter import calendar_provenance
from moex_spread_lab.proof.service import ProofService
from test_windows_catalog_store import _setup_published_workspace


def test_ruonia_content_change_invalidates_catalog_and_provenance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_published_workspace(tmp_path)
    path = tmp_path / "data/benchmark-cache/CBR_RUONIA.json"
    service = ProofService(tmp_path)
    original = catalog_store._materialize_base_catalog
    builds: list[int] = []

    def count(*args: Any, **kwargs: Any) -> dict[str, Any]:
        builds.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(catalog_store, "_materialize_base_catalog", count)
    try:
        service.catalog()
        old = path.read_text()
        stamp = path.stat().st_mtime_ns
        initial = sha256_file(path)
        before = service.calendar_data._shared_metadata()["ruonia"]
        assert calendar_provenance(tmp_path, {"pair": "SRH3/SRM3"})["ruonia_sha256"] == initial
        changed = old.replace("15.0", "16.0")
        assert changed != old and len(changed) == len(old)
        path.write_text(changed)
        os.utime(path, ns=(stamp, stamp))
        service.catalog()
        after = service.calendar_data._shared_metadata()["ruonia"]
        assert after != before
        assert len(builds) == 2
        artifact = json.loads((tmp_path / catalog_store.WINDOWS_CATALOG_REL).read_text())
        assert artifact["ruonia_sha256"] == sha256_file(path) != initial
        assert calendar_provenance(tmp_path, {"pair": "SRH3/SRM3"})["ruonia_sha256"] == sha256_file(
            path
        )
    finally:
        service.close()


def test_ruonia_change_during_catalog_build_cannot_publish(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_published_workspace(tmp_path)
    path = tmp_path / "data/benchmark-cache/CBR_RUONIA.json"
    original = payload_tools._build_catalog
    changed = False

    def build_and_mutate(*args: Any, **kwargs: Any) -> dict[str, Any]:
        nonlocal changed
        result = original(*args, **kwargs)
        if not changed:
            path.write_text(path.read_text().replace("15.0", "16.0"))
            changed = True
        return result

    monkeypatch.setattr(payload_tools, "_build_catalog", build_and_mutate)
    service = ProofService(tmp_path)
    try:
        with pytest.raises(W0Error, match="RUONIA changed"):
            service.catalog()
        assert not (tmp_path / catalog_store.WINDOWS_CATALOG_REL).exists()
    finally:
        service.close()
