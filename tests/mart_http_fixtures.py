"""Publish local synthetic browser/HTTP fixtures as validated mart generations."""

from __future__ import annotations

import json
from pathlib import Path

from moex_spread_lab.core.w0 import sha256_bytes
from moex_spread_lab.data.lake.inputs_manifest import build_inputs_manifest
from moex_spread_lab.data.lake.io import atomic_write_json
from moex_spread_lab.data.lake.refresh_publication import GENERATION_MANIFEST, publish_mart


def _normalize_hash(mapping: dict, key: str) -> None:
    value = mapping.get(key)
    if isinstance(value, str) and value and len(value) != 64:
        mapping[key] = sha256_bytes(value.encode())


def publish_fixture_mart(root: Path) -> None:
    for folder in ("candles", "candles-screen", "candles/1h"):
        for path in (root / "data/w1" / folder).glob("*_1[dh].json"):
            doc = json.loads(path.read_text())
            for row in doc.get("rows", []):
                row.setdefault("end", row["begin"])
                if isinstance(row.get("source"), dict):
                    _normalize_hash(row["source"], "raw_response_sha256")
            path.write_text(json.dumps(doc))
    for folder in ("spread-history-cache", "carry-history-cache", "carry-screen-history-cache"):
        directory = root / "data" / folder
        directory.mkdir(parents=True, exist_ok=True)
        for path in directory.glob("*.json"):
            doc = json.loads(path.read_text())
            _normalize_hash(doc, "raw_response_sha256")
            _normalize_hash(doc, "response_sha256")
            path.write_text(json.dumps(doc))
    benchmark = root / "data/benchmark/lqdt-lineage.json"
    doc = json.loads(benchmark.read_text())
    for row in doc.get("rows", []):
        row.setdefault("source_kind", "synthetic")
        row.setdefault("source_ticker", "LQDT")
    benchmark.write_text(json.dumps(doc))
    for name, vintage in (
        ("current-intake.json", "current_snapshot"),
        ("historical-contracts.json", "current_snapshot_fallback_assumed"),
    ):
        path = root / "data/w1" / name
        doc = json.loads(path.read_text()) if path.exists() else {"instruments": []}
        for row in doc.get("instruments", []):
            row.setdefault("lot_size", 100)
            row.setdefault("source_vintage", vintage)
            row.setdefault("historical_evidence", False)
        path.write_text(json.dumps(doc))
    registry = [
        {
            "pair_id": "CNYRUBF/CRZ6",
            "near": "CNYRUBF",
            "far": "CRZ6",
            "family": "perpetual_quarterly_same_asset",
        }
    ]
    manifest = build_inputs_manifest(
        root, registry=registry, timeframes=("1d",), as_of="2026-02-01"
    )
    atomic_write_json(root / GENERATION_MANIFEST, manifest)
    publish_mart(root)
