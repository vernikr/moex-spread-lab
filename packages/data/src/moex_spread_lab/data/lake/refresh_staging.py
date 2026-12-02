"""Presence-only resume and a unique-file integrity barrier before global publication."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

from moex_spread_lab.core.w0 import sha256_bytes

from ..iss.candle_coverage import verified_inventory
from ..iss.candle_sessions import verified_daily_sessions
from .bar_types import DataLakeError
from .io import atomic_write_bytes, atomic_write_json
from .legacy_series import LegacyCandleSeries, read_legacy_series
from .refresh_progress import Progress, window_progress


def allowed_paths(seg: dict[str, Any]) -> set[str]:
    return {
        f"data/w1/{folder}/{seg[leg]}_{seg['timeframe']}.json"
        for leg in ("near", "far")
        for folder in ("candles", "candles-screen", "candles/1h")
    }


def _verified_scope(
    rel: str,
    value: LegacyCandleSeries,
    verified: dict[str, tuple[str, str]] | None,
) -> tuple[str, str]:
    if verified is not None and rel in verified:
        return verified[rel]
    payload: dict[str, Any] = {**value.legacy_metadata, "rows": value.bars}
    proof = payload.get("candle_inventory")
    if not isinstance(proof, dict):
        raise DataLakeError("candle_retrieval_unverified")
    query: Any = cast(dict[str, Any], proof).get("query")
    if not isinstance(query, dict):
        raise DataLakeError("candle_retrieval_unverified")
    query = cast(dict[str, Any], query)
    start, end = query.get("from", ""), query.get("till", "")
    if not isinstance(start, str) or not isinstance(end, str):
        raise DataLakeError("candle_retrieval_unverified")
    if not verified_inventory(payload, start, end):
        raise DataLakeError("candle_retrieval_unverified")
    if value.interval == 24 and not verified_daily_sessions(payload, start, end):
        raise DataLakeError("candle_history_unverified")
    if verified is not None:
        verified[rel] = (start, end)
    return start, end


def _check_segment(
    seg: dict[str, Any],
    records: dict[str, str],
    series: dict[str, LegacyCandleSeries],
    verified: dict[str, tuple[str, str]] | None = None,
) -> None:
    seen: dict[str, set[str]] = {}
    for rel, digest in records.items():
        value = series[rel]
        if value.sha256 != digest or value.secid not in (seg["near"], seg["far"]):
            raise DataLakeError("staged identity or checksum mismatch")
        if value.timeframe != seg["timeframe"] or value.interval != (
            60 if seg["timeframe"] == "1h" else 24
        ):
            raise DataLakeError("staged interval mismatch")
        if Path(rel).name != f"{value.secid}_{value.timeframe}.json":
            raise DataLakeError("staged path mismatch")
        start, end = _verified_scope(rel, value, verified)
        if not start <= seg["window_from"] <= seg["window_till"] <= end:
            raise DataLakeError("candle_retrieval_unverified")
        seen[value.secid] = {
            r["begin"]
            for r in value.bars
            if seg["window_from"] <= r["begin"][:10] <= seg["window_till"]
        }
    if len(seen.get(seg["near"], set()) & seen.get(seg["far"], set())) < 2:
        raise DataLakeError("incomplete pair coverage")


class RefreshStaging:
    def __init__(self, path: Path, cache: dict[str, Any]):
        self.path = path
        self.cache = cache

    def available(self, seg: dict[str, Any]) -> bool:
        records = self.cache.get(seg["id"])
        if not isinstance(records, dict):
            return False
        paths = cast(dict[str, str], records)
        return (
            bool(paths)
            and set(paths) <= allowed_paths(seg)
            and all((self.path / rel).is_file() for rel in paths)
        )

    def store(self, seg: dict[str, Any], files: dict[str, bytes]) -> None:
        if not files or not set(files) <= allowed_paths(seg):
            raise DataLakeError("invalid staged file membership")
        for rel, raw in files.items():
            payload = json.loads(raw)
            if (
                not isinstance(payload, dict)
                or cast(dict[str, Any], payload).get("schema_version") != "iss-candles.v1"
                or not cast(dict[str, Any], payload).get("rows")
            ):
                raise DataLakeError("invalid download")
            atomic_write_bytes(self.path / rel, raw)
            digest = sha256_bytes(raw)
            # A newly downloaded shared leg supersedes older staged bytes, not its window checks.
            for records in self.cache.values():
                if isinstance(records, dict) and rel in records:
                    records[rel] = digest
        self.cache[seg["id"]] = {rel: sha256_bytes(raw) for rel, raw in files.items()}
        atomic_write_json(self.path / "completed.json", self.cache)

    def validate(
        self,
        segments: list[dict[str, Any]],
        reports: list[dict[str, Any]],
        cancelled: Callable[[], None] | None,
        progress: Progress | None = None,
    ) -> dict[str, bytes]:
        files: dict[str, bytes] = {}
        parsed: dict[str, LegacyCandleSeries] = {}
        invalid: set[str] = set()
        verified: dict[str, tuple[str, str]] = {}
        for index, (seg, report) in enumerate(zip(segments, reports, strict=True), start=1):
            if cancelled:
                cancelled()
            window_progress(progress, index, len(segments))
            records = self.cache.get(seg["id"], {})
            for rel in records:
                if rel in parsed or rel in invalid:
                    continue
                try:
                    raw = (self.path / rel).read_bytes()
                    parsed[rel] = read_legacy_series(self.path / rel, raw=raw)
                    files[rel] = raw
                except (OSError, ValueError):
                    invalid.add(rel)
            try:
                if not records or not set(records) <= allowed_paths(seg) or set(records) & invalid:
                    raise DataLakeError("invalid staged inputs")
                _check_segment(seg, records, parsed, verified)
            except (KeyError, ValueError) as exc:
                code = {
                    name: name
                    for name in ("candle_retrieval_unverified", "candle_history_unverified")
                }.get(str(exc), "invalid_data")
                report.update(obtained=False, reason_code=code)
                self.cache.pop(seg["id"], None)
        atomic_write_json(self.path / "completed.json", self.cache)
        return files
