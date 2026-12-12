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


CANDLE_SOURCE_LAYOUT = (
    ("candles_screen", "candles-screen"),
    ("candles", "candles"),
    ("candles_1h", "candles/1h"),
)


def candle_source_directories(timeframe: str) -> tuple[tuple[str, str], ...]:
    """Return the one canonical source order shared by legacy and mart readers."""
    return CANDLE_SOURCE_LAYOUT if timeframe == "1h" else CANDLE_SOURCE_LAYOUT[:2]


def candle_source_candidates(
    root: Path, secid: str, timeframe: str
) -> tuple[tuple[str, Path], ...]:
    return tuple(
        (name, root / "data/w1" / folder / f"{secid}_{timeframe}.json")
        for name, folder in candle_source_directories(timeframe)
    )


def candle_paths_for_timeframes(root: Path, timeframes: tuple[str, ...]) -> list[Path]:
    """Choose one physical file per series, using the reader's source precedence."""
    selected: dict[str, Path] = {}
    for timeframe in timeframes:
        for _, folder in candle_source_directories(timeframe):
            directory = root / "data/w1" / folder
            for path in directory.glob(f"*_{timeframe}.json"):
                selected.setdefault(path.name, path)
    return sorted(selected.values())


def resolve_h1_source(
    root: Path,
    secid: str,
) -> tuple[Path | None, dict[str, Any]]:
    """Single offline H1 source resolver shared by screener, calendar, and intake."""
    resolved_root = root.resolve()
    candidates = candle_source_candidates(resolved_root, secid, "1h")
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


def resolve_candle_source(root: Path, secid: str, timeframe: str) -> Path | None:
    """Resolve the first existing source without changing timeframe precedence."""
    if timeframe == "1h":
        return resolve_h1_source(root, secid)[0]
    for _, path in candle_source_candidates(root, secid, timeframe):
        if path.is_file():
            return path
    return None
