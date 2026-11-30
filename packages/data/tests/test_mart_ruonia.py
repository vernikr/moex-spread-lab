"""RUONIA must be verified, pinned and included in generation identity."""

import json
from pathlib import Path

import pytest

from moex_spread_lab.core.w0 import canonical_bytes, sha256_bytes
from moex_spread_lab.data.lake.bar_types import DataLakeError
from moex_spread_lab.data.lake.mart_builder import build_mart
from moex_spread_lab.data.lake.mart_reader import MartReader
from moex_spread_lab.data.lake.refresh_publication import publish_mart
from test_mart_builder import _fixture


def _write_rates(root: Path, rate: float = 15.0) -> Path:
    path = root / "data/benchmark-cache/CBR_RUONIA.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"rows": [{"date": "2026-01-01", "rate": rate}]}))
    return path


def test_ruonia_is_pinned_and_changes_generation_only_on_publication(tmp_path: Path) -> None:
    _fixture(tmp_path)
    source = _write_rates(tmp_path)
    first = publish_mart(tmp_path)
    reader = MartReader(tmp_path)
    assert reader.ruonia_rates() == (["2026-01-01"], {"2026-01-01": 0.15})
    assert first["ruonia_input_sha256"] == sha256_bytes(source.read_bytes())
    _write_rates(tmp_path, 16.0)
    assert reader.ruonia_rates() == (["2026-01-01"], {"2026-01-01": 0.15})
    second = publish_mart(tmp_path)
    assert first["mart_sha256"] != second["mart_sha256"]
    assert MartReader(tmp_path).ruonia_rates() == (["2026-01-01"], {"2026-01-01": 0.16})
    assert reader.ruonia_rates() == (["2026-01-01"], {"2026-01-01": 0.15})


def test_missing_and_corrupt_ruonia_do_not_invent_rates(tmp_path: Path) -> None:
    _fixture(tmp_path)
    build_mart(tmp_path, tmp_path / "data/mart")
    with pytest.raises(DataLakeError, match="absent"):
        MartReader(tmp_path).ruonia_rates()
    path = _write_rates(tmp_path)
    path.write_text('{"rows": [{"date": "2026-01-01", "rate": "nan"}]}')
    with pytest.raises(DataLakeError, match="invalid RUONIA"):
        build_mart(tmp_path, tmp_path / "bad-mart")


def test_old_generation_can_be_rebuilt_with_ruonia(tmp_path: Path) -> None:
    _fixture(tmp_path)
    _write_rates(tmp_path)
    publish_mart(tmp_path)
    manifest_path = tmp_path / "data/mart/mart-manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["tables"].pop("ruonia.parquet")
    manifest.pop("ruonia_input_sha256")
    (tmp_path / "data/mart/ruonia.parquet").unlink()
    manifest.pop("mart_sha256")
    manifest["mart_sha256"] = sha256_bytes(canonical_bytes(manifest))
    manifest_path.write_text(json.dumps(manifest))
    with pytest.raises(DataLakeError, match="run build-mart"):
        MartReader(tmp_path).ruonia_rates()
    publish_mart(tmp_path)
    assert MartReader(tmp_path).ruonia_rates() == (["2026-01-01"], {"2026-01-01": 0.15})


def test_corrupt_ruonia_table_invalidates_verified_mart(tmp_path: Path) -> None:
    _fixture(tmp_path)
    _write_rates(tmp_path)
    publish_mart(tmp_path)
    (tmp_path / "data/mart/ruonia.parquet").write_bytes(b"bad")
    with pytest.raises(DataLakeError, match="table hash"):
        MartReader(tmp_path)


def test_duplicate_dates_and_numeric_strings_keep_legacy_last_row_semantics(tmp_path: Path) -> None:
    _fixture(tmp_path)
    source = _write_rates(tmp_path)
    source.write_text(
        json.dumps(
            {
                "rows": [
                    {"date": "2026-01-02", "rate": "12.5"},
                    {"date": "2026-01-01", "rate": 0},
                    {"date": "2026-01-02", "rate": 13},
                ]
            }
        )
    )
    publish_mart(tmp_path)
    assert MartReader(tmp_path).ruonia_rates() == (
        ["2026-01-01", "2026-01-02"],
        {"2026-01-01": 0.0, "2026-01-02": 0.13},
    )
