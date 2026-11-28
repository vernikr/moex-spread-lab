"""Shared candle types and the single offline H1 source resolver."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from moex_spread_lab.core.w0 import W0Error

LEGACY_CANDLE_SCHEMA = "iss-candles.v1"


class DataLakeError(W0Error):
    """Raised when an on-disk candle dataset cannot pass the data-lake contract."""


@dataclass(frozen=True)
class BarSeries:
    """Business-facing candle rows detached from their physical representation."""

    schema_version: str
    secid: str | None
    interval: int | None
    timeframe: str | None
    rows: tuple[dict[str, Any], ...]
    source_path: str
    source_sha256: str
    backend: str
    cache_key: tuple[Any, ...]
    metadata: dict[str, Any]


def _h1_candidate_paths(root: Path, secid: str) -> tuple[tuple[str, Path], ...]:
    return (
        ("candles_screen", root / "data/w1/candles-screen" / f"{secid}_1h.json"),
        ("candles", root / "data/w1/candles" / f"{secid}_1h.json"),
        ("candles_1h", root / "data/w1/candles/1h" / f"{secid}_1h.json"),
    )


def resolve_h1_source(
    root: Path,
    secid: str,
) -> tuple[Path | None, dict[str, Any]]:
    """Single offline H1 source resolver shared by screener, calendar, and intake."""
    resolved_root = root.resolve()
    candidates = _h1_candidate_paths(resolved_root, secid)
    expected_paths = [p.relative_to(resolved_root).as_posix() for _, p in candidates]
    for source_name, path in candidates:
        if path.is_file():
            return path, {
                "source": source_name,
                "expected_paths": expected_paths,
                "found_at": path.relative_to(resolved_root).as_posix(),
                "code": "ok",
            }
    return None, {
        "source": None,
        "expected_paths": expected_paths,
        "found_at": None,
        "code": "no_local_file",
    }
