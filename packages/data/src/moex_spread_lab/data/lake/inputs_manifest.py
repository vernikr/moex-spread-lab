"""Offline inputs coverage manifest (msl.inputs-manifest.v1)."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any, cast

from moex_spread_lab.core.w0 import canonical_bytes, sha256_bytes, sha256_file
from moex_spread_lab.data import universe as _universe

from .bar_types import DataLakeError, resolve_h1_source
from .io import atomic_write_json

INPUTS_MANIFEST_SCHEMA = "msl.inputs-manifest.v1"
MANIFEST_RELATIVE_PATH = "data/inputs-manifest.json"
VALID_STATUSES = frozenset({"complete", "partial", "absent", "not_applicable"})


def manifest_path(root: Path) -> Path:
    return root.resolve() / MANIFEST_RELATIVE_PATH


def _load_contracts(root: Path) -> dict[str, dict[str, Any]]:
    instruments: dict[str, dict[str, Any]] = {}
    for rel in ("data/w1/current-intake.json", "data/w1/historical-contracts.json"):
        path = root / rel
        try:
            payload: object = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(payload, dict):
            continue
        rows = cast(dict[str, Any], payload).get("instruments")
        if not isinstance(rows, list):
            continue
        for raw_row in cast(list[Any], rows):
            if not isinstance(raw_row, dict):
                continue
            row = cast(dict[str, Any], raw_row)
            secid = row.get("secid")
            if secid:
                instruments[str(secid)] = row
    return instruments


def classify_segment(
    expiry: str | None,
    window_from: str,
    window_till: str,
    *,
    trading_days: set[str] | None = None,
) -> str:
    """Classify a segment as applicable or not_applicable (Class A expired / Class B non-trading)."""
    if expiry and window_from and expiry < window_from:
        return "not_applicable"
    if trading_days is not None and not any(
        window_from <= day <= window_till for day in trading_days
    ):
        return "not_applicable"
    return "applicable"


def _resolve_leg_path(root: Path, secid: str, timeframe: str) -> Path | None:
    if timeframe == "1h":
        path, _ = resolve_h1_source(root, secid)
        return path
    for folder in ("data/w1/candles-screen", "data/w1/candles"):
        candidate = root / folder / f"{secid}_{timeframe}.json"
        if candidate.is_file():
            return candidate
    return None


def _read_candle_dates(path: Path) -> set[str]:
    try:
        payload: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    if not isinstance(payload, dict):
        return set()
    rows = cast(dict[str, Any], payload).get("rows")
    if not isinstance(rows, list):
        return set()
    dates: set[str] = set()
    for raw_row in cast(list[Any], rows):
        if not isinstance(raw_row, dict):
            continue
        row = cast(dict[str, Any], raw_row)
        if row.get("begin") and row.get("close") is not None:
            dates.add(str(row["begin"]))
    return dates


def _missing_pair_entry(
    pair: dict[str, str],
    timeframe: str,
    expiry: str | None,
    status: str,
    reason_code: str,
) -> dict[str, Any]:
    return {
        "pair_id": pair["pair_id"],
        "near": pair["near"],
        "far": pair["far"],
        "timeframe": timeframe,
        "from": None,
        "till": None,
        "rows": 0,
        "sha256": None,
        "status": status,
        "reason_code": reason_code,
        "expiry": expiry,
    }


def _pair_tf_entry(
    root: Path,
    pair: dict[str, str],
    timeframe: str,
    instruments: dict[str, dict[str, Any]],
    *,
    as_of: str | None = None,
    trading_days: set[str] | None = None,
) -> dict[str, Any]:
    pair_id, near, far = pair["pair_id"], pair["near"], pair["far"]
    expiry = cast(str | None, instruments.get(far, {}).get("expiry"))
    win_from, win_till = _universe.HISTORY_WINDOWS.get(pair_id, ("", ""))
    eff_from = as_of or win_from
    try:
        near_path = _resolve_leg_path(root, near, timeframe)
        far_path = _resolve_leg_path(root, far, timeframe)
    except DataLakeError:
        return _missing_pair_entry(pair, timeframe, expiry, "absent", "seal_mismatch")
    if near_path is None or far_path is None:
        seg_class = classify_segment(expiry, eff_from, win_till, trading_days=trading_days)
        if seg_class == "not_applicable":
            return _missing_pair_entry(pair, timeframe, expiry, "not_applicable", "not_applicable")
        status = "partial" if (near_path is not None or far_path is not None) else "absent"
        code = "h1_outside_known_paths" if timeframe == "1h" else "no_local_file"
        return _missing_pair_entry(pair, timeframe, expiry, status, code)
    common = _read_candle_dates(near_path) & _read_candle_dates(far_path)
    h_from = min(common)[:10] if common else None
    h_till = max(common)[:10] if common else None
    digest = sha256_bytes(
        canonical_bytes({"near": sha256_file(near_path), "far": sha256_file(far_path)})
    )
    status = "complete" if len(common) >= 2 else "partial"
    code = "ok" if len(common) >= 2 else "few_observations"
    return {
        "pair_id": pair_id,
        "near": near,
        "far": far,
        "timeframe": timeframe,
        "from": h_from,
        "till": h_till,
        "rows": len(common),
        "sha256": digest,
        "status": status,
        "reason_code": code,
        "expiry": expiry,
    }


def _summarize_manifest(
    pairs_map: dict[str, dict[str, dict[str, Any]]],
    *,
    timeframe: str = "1d",
) -> dict[str, Any]:
    pairs_total = 0
    pairs_ready = 0
    h1_tills: list[str] = []
    missing_by_code: dict[str, int] = {}
    for tf_map in pairs_map.values():
        h1_entry = tf_map.get("1h")
        if h1_entry and isinstance(h1_entry.get("till"), str):
            h1_tills.append(str(h1_entry["till"]))
        entry = tf_map.get(timeframe)
        if entry is None or entry["status"] == "not_applicable":
            continue
        pairs_total += 1
        if entry["status"] == "complete":
            pairs_ready += 1
        else:
            code = str(entry.get("reason_code") or "unknown")
            missing_by_code[code] = missing_by_code.get(code, 0) + 1
    return {
        "pairs_total": pairs_total,
        "pairs_ready": pairs_ready,
        "h1_till": max(h1_tills) if h1_tills else None,
        "missing_by_code": dict(sorted(missing_by_code.items())),
    }


def build_inputs_manifest(
    root: Path,
    *,
    registry: Sequence[dict[str, str]] = _universe.PAIRS,
    timeframes: Sequence[str] = ("1d", "1h"),
    generated_at: str = "",
    as_of: str | None = None,
    trading_days: set[str] | None = None,
) -> dict[str, Any]:
    """Build a deterministic, offline coverage manifest from local files and contract book."""
    resolved = root.resolve()
    instruments = _load_contracts(resolved)
    pairs_map: dict[str, dict[str, dict[str, Any]]] = {}
    for pair in sorted(registry, key=lambda item: item["pair_id"]):
        pid = pair["pair_id"]
        pairs_map[pid] = {
            tf: _pair_tf_entry(
                resolved,
                pair,
                tf,
                instruments,
                as_of=as_of,
                trading_days=trading_days,
            )
            for tf in timeframes
        }
    body: dict[str, Any] = {
        "schema_version": INPUTS_MANIFEST_SCHEMA,
        "generated_at": generated_at,
        "pairs": pairs_map,
        "summary": _summarize_manifest(pairs_map),
    }
    manifest_sha = sha256_bytes(canonical_bytes(body))
    return {**body, "manifest_sha256": manifest_sha}


def write_inputs_manifest(
    root: Path,
    *,
    registry: Sequence[dict[str, str]] = _universe.PAIRS,
    timeframes: Sequence[str] = ("1d", "1h"),
    generated_at: str = "",
    as_of: str | None = None,
) -> dict[str, Any]:
    payload = build_inputs_manifest(
        root,
        registry=registry,
        timeframes=timeframes,
        generated_at=generated_at,
        as_of=as_of,
    )
    atomic_write_json(manifest_path(root), payload)
    return payload


def read_inputs_manifest(root: Path) -> dict[str, Any] | None:
    path = manifest_path(root)
    try:
        raw: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    data = cast(dict[str, Any], raw)
    if data.get("schema_version") != INPUTS_MANIFEST_SCHEMA:
        return None
    return data


def coverage_health(root: Path, *, timeframe: str = "1d") -> dict[str, Any]:
    manifest = read_inputs_manifest(root) or build_inputs_manifest(root)
    summary = _summarize_manifest(manifest.get("pairs", {}), timeframe=timeframe)
    return {**summary, "manifest_sha256": manifest.get("manifest_sha256")}
