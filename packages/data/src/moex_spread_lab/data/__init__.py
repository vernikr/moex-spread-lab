"""MOEX Spread Lab Layer 1 data package: ISS intake, Parquet lake, retention, universe, and benchmark."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .iss import HISTORY_FIELDS, fetch_candle_series, fetch_iss_catalog, history_url
from .universe import ASSETS, PAIRS

if TYPE_CHECKING:
    from .benchmark import build_lineage, collect_benchmark_sources
    from .lake import (
        DataLakeError,
        LegacyCandleSeries,
        LegacyJsonBarStore,
        MarketDataStore,
        ParquetBarStore,
        RawResponseArchive,
    )
    from .retention.data_inventory import build_data_inventory

_LAZY = {
    "DataLakeError": ".lake",
    "LegacyCandleSeries": ".lake",
    "LegacyJsonBarStore": ".lake",
    "MarketDataStore": ".lake",
    "ParquetBarStore": ".lake",
    "RawResponseArchive": ".lake",
    "build_data_inventory": ".retention.data_inventory",
    "build_lineage": ".benchmark",
    "collect_benchmark_sources": ".benchmark",
}

__all__ = [
    "ASSETS",
    "HISTORY_FIELDS",
    "PAIRS",
    "DataLakeError",
    "LegacyCandleSeries",
    "LegacyJsonBarStore",
    "MarketDataStore",
    "ParquetBarStore",
    "RawResponseArchive",
    "build_data_inventory",
    "build_lineage",
    "collect_benchmark_sources",
    "fetch_candle_series",
    "fetch_iss_catalog",
    "history_url",
]


def __getattr__(name: str) -> Any:
    """Import the pyarrow-backed lake and retention exports only when a caller needs them."""
    module = _LAZY.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    from importlib import import_module

    value = getattr(import_module(module, __name__), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(__all__)
