"""Tests for msl.inputs-manifest.v1 builder, reproducibility, and A/B/C classification."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from moex_spread_lab.core.w0 import canonical_bytes
from moex_spread_lab.data import universe as _universe
from moex_spread_lab.data.lake.bar_types import DataLakeError
from moex_spread_lab.data.lake.inputs_manifest import (
    INPUTS_MANIFEST_SCHEMA,
    build_inputs_manifest,
    classify_segment,
    coverage_health,
    manifest_path,
    read_inputs_manifest,
    write_inputs_manifest,
)


def _write_candles(path: Path, secid: str, interval: int, rows: list[tuple[str, float]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "schema_version": "iss-candles.v1",
                "secid": secid,
                "interval": interval,
                "rows": [{"begin": ts, "open": px, "close": px, "volume": 200} for ts, px in rows],
            }
        ),
        encoding="utf-8",
    )


def test_build_inputs_manifest_is_byte_reproducible(tmp_path: Path) -> None:
    pair = _universe.PAIRS[0]
    rows = [("2026-06-01 00:00:00", 100.0), ("2026-06-02 00:00:00", 101.0)]
    _write_candles(tmp_path / f"data/w1/candles/{pair['near']}_1d.json", pair["near"], 24, rows)
    _write_candles(tmp_path / f"data/w1/candles/{pair['far']}_1d.json", pair["far"], 24, rows)

    first = build_inputs_manifest(tmp_path, registry=(pair,))
    second = build_inputs_manifest(tmp_path, registry=(pair,))
    assert canonical_bytes(first) == canonical_bytes(second)
    assert first["schema_version"] == INPUTS_MANIFEST_SCHEMA
    assert first["manifest_sha256"] == second["manifest_sha256"]

    d1 = first["pairs"][pair["pair_id"]]["1d"]
    assert d1["status"] == "usable"
    assert d1["retrieval"] == "unverified"
    assert d1["session_gaps"] == "unverified"
    assert d1["rows"] == 2
    assert d1["from"] == "2026-06-01"
    assert d1["till"] == "2026-06-02"
    assert d1["sha256"] is not None

    h1 = first["pairs"][pair["pair_id"]]["1h"]
    assert h1["status"] == "absent"
    assert h1["reason_code"] == "h1_outside_known_paths"

    write_inputs_manifest(tmp_path, registry=(pair,))
    assert manifest_path(tmp_path).is_file()
    loaded = read_inputs_manifest(tmp_path)
    assert loaded == first


def test_standalone_manifest_writer_cannot_replace_active_generation_manifest(
    tmp_path: Path,
) -> None:
    active = tmp_path / "data/w1/inputs-manifest.json"
    active.parent.mkdir(parents=True)
    active.write_bytes(b"published generation manifest")

    with pytest.raises(DataLakeError, match="complete data/w1 generation"):
        write_inputs_manifest(tmp_path)
    assert active.read_bytes() == b"published generation manifest"


def test_class_a_and_b_not_applicable_not_counted_as_missing(tmp_path: Path) -> None:
    # Class A: expired contract before window start
    assert classify_segment("2025-12-18", "2026-01-01", "2026-03-01") == "not_applicable"
    # Class B: no trading days in window
    assert (
        classify_segment("2026-09-17", "2026-01-01", "2026-01-03", trading_days={"2026-01-05"})
        == "not_applicable"
    )
    # Class C: applicable missing data
    assert (
        classify_segment("2026-09-17", "2026-01-01", "2026-01-10", trading_days={"2026-01-05"})
        == "applicable"
    )

    pair = _universe.PAIRS[0]
    intake = tmp_path / "data/w1/current-intake.json"
    intake.parent.mkdir(parents=True, exist_ok=True)
    intake.write_text(
        json.dumps({"instruments": [{"secid": pair["far"], "expiry": "2024-01-01"}]}),
        encoding="utf-8",
    )
    manifest = build_inputs_manifest(tmp_path, registry=(pair,), as_of="2026-06-01")
    entry = manifest["pairs"][pair["pair_id"]]["1d"]
    assert entry["status"] == "not_applicable"
    assert manifest["summary"]["pairs_total"] == 0
    assert manifest["summary"]["missing_by_code"] == {}

    write_inputs_manifest(tmp_path, registry=(pair,), as_of="2026-06-01")
    health = coverage_health(tmp_path, timeframe="1d")
    assert health["pairs_total"] == 0
    assert health["missing_by_code"] == {}
    assert health["manifest_sha256"] == manifest["manifest_sha256"]


def test_shared_legs_are_read_once_and_the_manifest_bytes_are_unchanged(tmp_path, monkeypatch):
    """#466: a perpetual leg shared by many pairs is read/hashed/proven once per build."""
    from moex_spread_lab.data.lake import inputs_manifest

    pairs = tuple(p for p in _universe.PAIRS if p["near"] == "CNYRUBF")[:5]
    rows = [("2026-06-01 00:00:00", 100.0), ("2026-06-02 00:00:00", 101.0)]
    candles = tmp_path / "data/w1/candles"
    _write_candles(candles / "CNYRUBF_1d.json", "CNYRUBF", 24, rows)
    for pair in pairs[:3]:
        _write_candles(candles / f"{pair['far']}_1d.json", pair["far"], 24, rows)
    (candles / f"{pairs[3]['far']}_1d.json").write_text("{not json", encoding="utf-8")
    bom = b"\xef\xbb\xbf" + json.dumps({"rows": [{"begin": rows[0][0], "close": 1}]}).encode()
    (candles / f"{pairs[4]['far']}_1d.json").write_bytes(bom)

    reads: dict[str, int] = {}
    original = Path.read_bytes

    def counting(path: Path) -> bytes:
        reads[path.name] = reads.get(path.name, 0) + 1
        return original(path)

    monkeypatch.setattr(Path, "read_bytes", counting)
    cached = canonical_bytes(build_inputs_manifest(tmp_path, registry=pairs, as_of="2026-07-01"))
    assert reads["CNYRUBF_1d.json"] == 1
    assert all(count == 1 for count in reads.values())

    class Uncached(inputs_manifest._LegFiles):
        def coverage(self, path):
            self.__init__()
            return super().coverage(path)

        def proof(self, path, secid, timeframe):
            self.__init__()
            return super().proof(path, secid, timeframe)

    monkeypatch.setattr(inputs_manifest, "_LegFiles", Uncached)
    uncached = canonical_bytes(build_inputs_manifest(tmp_path, registry=pairs, as_of="2026-07-01"))
    assert cached == uncached
    assert reads["CNYRUBF_1d.json"] > 1
