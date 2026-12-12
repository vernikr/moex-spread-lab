from __future__ import annotations

import json
import re
from dataclasses import FrozenInstanceError
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest

from moex_spread_lab.core.w0 import canonical_bytes, sha256_bytes
from moex_spread_lab.data.iss import iss_http
from moex_spread_lab.data.lake.bar_types import DataLakeError
from moex_spread_lab.data.lake.inputs_manifest import (
    build_inputs_manifest,
    coverage_health_from_mart,
)
from moex_spread_lab.data.lake.legacy_series import LegacyJsonBarStore
from moex_spread_lab.data.lake.mart_builder import build_mart
from moex_spread_lab.data.lake.mart_reader import MartProvenance, MartReader
from test_mart_builder import _fixture


def test_reader_parity_and_no_source_reads_after_open(tmp_path, monkeypatch):
    _fixture(tmp_path)
    now = datetime(2026, 11, 28, 12, tzinfo=UTC)
    monkeypatch.setattr(iss_http, "_cache_now", lambda: now)
    page = tmp_path / "data/spread-history-cache/page.json"
    page.write_text(
        json.dumps(
            {
                "cached_at": now.isoformat(),
                "url": iss_http.history_url("NEAR", "2026-01-01", "2026-01-02", 0),
                "payload": {
                    "history": {
                        "columns": ["TRADEDATE", "CLOSE", "VOLUME"],
                        "data": [["2026-01-01", 11, 15]],
                    }
                },
            }
        )
    )
    source = tmp_path / "data/w1/candles/NEAR_1d.json"
    expected = LegacyJsonBarStore().read(source)
    dest = tmp_path / "data/mart"
    build_mart(tmp_path, dest)
    reader = MartReader(tmp_path)
    source.unlink()
    page.unlink()
    first = reader.read(source)
    first.rows[0]["close"] = -999
    first.metadata["timeframe"] = "poisoned"
    assert reader.read(source).rows == expected.rows
    assert reader.read(source).metadata["timeframe"] == "1d"
    assert reader.read(source).cache_key != reader.read(source, columns=["begin"]).cache_key
    assert reader.read(source, columns=["begin", "close"]).rows == tuple(
        {k: row[k] for k in ("begin", "close")} for row in expected.rows
    )

    columns = reader.candle_columns(source, ("begin", "close"))
    columns["begin"][0] = "poisoned"
    assert (
        reader.candle_columns(source, ("begin", "close"))["begin"][0] == expected.rows[0]["begin"]
    )

    pages = reader.history_pages()
    pages[0]["page"] = "poisoned"
    assert reader.history_pages()[0]["page"] == "data/spread-history-cache/page.json"
    history = reader.history_rows("data/spread-history-cache/page.json")
    history[0]["CLOSE"] = -999
    assert reader.history_rows("data/spread-history-cache/page.json") == [
        {"TRADEDATE": "2026-01-01", "CLOSE": 11, "VOLUME": 15}
    ]

    _, _, metadata = reader.series_source(source)
    metadata["timeframe"] = "poisoned"
    assert reader.series_source(source)[2]["timeframe"] == "1d"
    exposed = reader.series
    next(iter(exposed.values()))["metadata"]["timeframe"] = "poisoned"
    assert reader.read(source).metadata["timeframe"] == "1d"
    assert reader.benchmark_marks() == (["2026-01-01"], {"2026-01-01": 1.1})
    assert {row["secid"] for row in reader.contracts()} == {"NEAR", "FAR"}
    with pytest.raises(DataLakeError, match="not registered"):
        reader.read(tmp_path / "missing.json")


def test_reader_exposes_frozen_scalar_provenance_without_public_manifest(
    tmp_path: Path,
) -> None:
    _fixture(tmp_path)
    inputs = build_inputs_manifest(
        tmp_path,
        registry=[{"pair_id": "NEAR/FAR", "near": "NEAR", "far": "FAR"}],
        timeframes=["1d"],
        as_of="2026-01-04",
    )
    (tmp_path / "data/w1/inputs-manifest.json").write_text(json.dumps(inputs))
    build_mart(tmp_path, tmp_path / "data/mart")
    reader = MartReader(tmp_path)

    assert not hasattr(reader, "manifest")
    assert "_manifest" not in reader.__dict__
    prov = reader.provenance
    assert prov.inputs_manifest_sha256 == inputs["manifest_sha256"]
    assert re.fullmatch(r"[0-9a-f]{64}", prov.benchmark_input_sha256)
    assert re.fullmatch(r"[0-9a-f]{64}", prov.current_contracts_sha256)
    assert prov.historical_contracts_sha256 is None or re.fullmatch(
        r"[0-9a-f]{64}", prov.historical_contracts_sha256
    )
    assert prov.ruonia_input_sha256 is None
    mutable = cast("Any", prov)
    with pytest.raises(FrozenInstanceError):
        mutable.benchmark_input_sha256 = "0" * 64
    with pytest.raises(FrozenInstanceError):
        mutable.ruonia_input_sha256 = "1" * 64
    with pytest.raises(DataLakeError, match="absent"):
        reader.require_ruonia()
    health = coverage_health_from_mart(tmp_path, reader)
    assert health["published"] is True
    assert health["manifest_sha256"] == inputs["manifest_sha256"]


def test_provenance_preserves_optional_none_and_combines_contract_inputs() -> None:
    cur, hist, bench, inputs = "a" * 64, "b" * 64, "c" * 64, "d" * 64
    base = {
        "inputs_manifest_sha256": inputs,
        "benchmark_input_sha256": bench,
        "contract_input_sha256": {"data/w1/current-intake.json": cur},
    }
    current_only = MartProvenance.from_manifest(base)
    assert current_only.contracts_sha256 == cur
    assert current_only.historical_contracts_sha256 is None
    assert current_only.ruonia_input_sha256 is None

    explicit_null = MartProvenance.from_manifest({**base, "ruonia_input_sha256": None})
    assert explicit_null.ruonia_input_sha256 is None

    combined = MartProvenance.from_manifest(
        {
            **base,
            "contract_input_sha256": {
                "data/w1/current-intake.json": cur,
                "data/w1/historical-contracts.json": hist,
            },
            "ruonia_input_sha256": "e" * 64,
        }
    )
    assert combined.historical_contracts_sha256 == hist
    assert combined.contracts_sha256 == sha256_bytes(f"{cur}:{hist}".encode("ascii"))
    assert combined.ruonia_input_sha256 == "e" * 64
    assert combined.inputs_manifest_sha256 == inputs


def test_old_generation_provenance_reports_missing_ruonia_key_as_none(tmp_path: Path) -> None:
    _fixture(tmp_path)
    rates = tmp_path / "data/benchmark-cache/CBR_RUONIA.json"
    rates.parent.mkdir(parents=True)
    rates.write_text(json.dumps({"rows": [{"date": "2026-01-01", "rate": 15.0}]}))
    build_mart(tmp_path, tmp_path / "data/mart")
    manifest_path = tmp_path / "data/mart/mart-manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["tables"].pop("ruonia.parquet")
    manifest.pop("ruonia_input_sha256")
    (tmp_path / "data/mart/ruonia.parquet").unlink()
    manifest.pop("mart_sha256")
    manifest["mart_sha256"] = sha256_bytes(canonical_bytes(manifest))
    manifest_path.write_text(json.dumps(manifest))

    reader = MartReader(tmp_path)
    assert reader.provenance.ruonia_input_sha256 is None
    with pytest.raises(DataLakeError, match="run build-mart"):
        reader.require_ruonia()


def test_reader_rejects_corrupt_generation(tmp_path):
    _fixture(tmp_path)
    dest = tmp_path / "data/mart"
    build_mart(tmp_path, dest)
    (dest / "history.parquet").write_bytes(b"bad")
    with pytest.raises(DataLakeError):
        MartReader(tmp_path)


def test_contract_table_preserves_late_nested_fields():
    from moex_spread_lab.data.lake.mart_builder import _table
    from moex_spread_lab.data.lake.mart_reader import _restore_contract

    terms = [
        {"secid": "A", "tick_size": 1.0},
        {
            "secid": "B",
            "tick_size": 0.1,
            "tick_size_source": {"basis": "fallback", "source": {"url": "x"}},
        },
        {
            "secid": "C",
            "tick_size": 0.1,
            "tick_size_source": {"basis": "history", "source": {"sha": None}},
        },
    ]
    assert [_restore_contract(row) for row in _table(terms).to_pylist()] == terms


def test_benchmark_rows_are_from_the_verified_snapshot(tmp_path):
    _fixture(tmp_path)
    build_mart(tmp_path, tmp_path / "data/mart")
    reader = MartReader(tmp_path)
    expected = reader.benchmark_rows()
    (tmp_path / "data/mart/benchmark.parquet").write_bytes(b"corrupt")
    assert reader.benchmark_rows() == expected
    with pytest.raises(DataLakeError):
        MartReader(tmp_path)


def test_projection_matches_full_row_filtering(tmp_path):
    """Projected reads must equal full-row filtering, including sparse keys."""
    _fixture(tmp_path)
    candle = tmp_path / "data/w1/candles/NEAR_1d.json"
    candle.write_text(
        json.dumps(
            {
                "schema_version": "iss-candles.v1",
                "secid": "NEAR",
                "timeframe": "1d",
                "interval": 24,
                "rows": [
                    {
                        "begin": "2026-01-01 00:00:00",
                        "end": "2026-01-01 23:59:59",
                        "open": 9,
                        "close": 10,
                        "volume": 5,
                    },
                    {
                        "begin": "2026-01-02 00:00:00",
                        "end": "2026-01-02 23:59:59",
                        "close": 11,
                        "volume": 6,
                    },
                    {
                        "begin": "2026-01-03 00:00:00",
                        "end": "2026-01-03 23:59:59",
                        "close": 12,
                        "volume": 7,
                        "price_proxy": "12",
                        "price_proxy_kind": "candle_close",
                    },
                    {
                        "begin": "2026-01-04 00:00:00",
                        "end": "2026-01-04 23:59:59",
                        "close": 13,
                        "volume": 8,
                        "source": {
                            "url": "u",
                            "received_at": "r",
                            "raw_response_sha256": "a" * 64,
                        },
                    },
                ],
            }
        )
    )
    pair = {"pair_id": "NEAR/FAR", "near": "NEAR", "far": "FAR"}
    manifest = build_inputs_manifest(
        tmp_path, registry=[pair], timeframes=["1d"], as_of="2026-01-04"
    )
    (tmp_path / "data/w1/inputs-manifest.json").write_text(json.dumps(manifest))
    build_mart(tmp_path, tmp_path / "data/mart")
    reader = MartReader(tmp_path)
    source = tmp_path / "data/w1/candles/NEAR_1d.json"
    full = reader.read(source)
    assert [sorted(row) for row in full.rows] == [
        ["begin", "close", "end", "open", "volume"],
        ["begin", "close", "end", "volume"],
        ["begin", "close", "end", "price_proxy", "price_proxy_kind", "volume"],
        ["begin", "close", "end", "source", "volume"],
    ]
    assert full.rows[2]["price_proxy"] == "12"
    assert full.rows[3]["source"] == {
        "url": "u",
        "received_at": "r",
        "raw_response_sha256": "a" * 64,
    }
    for requested in (
        (),
        ("begin", "close"),
        ("begin", "open", "close", "volume", "price_proxy_kind"),
        ("price_proxy",),
        ("source", "begin"),
        ("begin", "source", "price_proxy", "price_proxy_kind"),
        ("series", "begin"),
        ("begin", "begin"),
    ):
        projected = reader.read(source, columns=requested)
        expected = tuple(
            {
                **{k: row[k] for k in requested if k in row},
                **(
                    {"price_proxy_kind": row["price_proxy_kind"]}
                    if "price_proxy_kind" in row
                    else {}
                ),
            }
            for row in full.rows
        )
        assert projected.rows == expected, requested
        assert projected.cache_key == (*full.cache_key, tuple(requested))
