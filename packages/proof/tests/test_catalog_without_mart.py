"""The old filesystem fingerprint cache must not be revived for fixture catalogs."""

from pathlib import Path
from unittest.mock import patch

from moex_spread_lab.core import derived_cache
from moex_spread_lab.proof import payload_tools
from moex_spread_lab.proof.service import ProofService
from proof_fixtures import two_calendar_windows


def test_legacy_file_sprawl_cache_api_is_retired() -> None:
    for name in ("fingerprint", "contributing_files", "load_bytes", "store_bytes", "cache_dir"):
        assert not hasattr(derived_cache, name)


def test_fixture_catalog_builds_without_creating_legacy_cache(tmp_path: Path) -> None:
    two_calendar_windows(tmp_path)
    service = ProofService(tmp_path)
    try:
        with patch.object(
            payload_tools, "_build_catalog", wraps=payload_tools._build_catalog
        ) as build:
            assert service.catalog() == service.catalog()
            assert build.call_count == 2
        assert not (tmp_path / "data/analytics/derived-cache").exists()
    finally:
        service.close()
