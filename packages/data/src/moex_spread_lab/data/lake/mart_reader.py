"""Read verified immutable mart generations without legacy JSON access."""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Iterable
from pathlib import Path
from threading import Lock
from typing import Any, cast

import pyarrow as pa
import pyarrow.parquet as pq

from moex_spread_lab.core.constants import (
    MARKET_STORE_CACHE_CAP,
)

from .bar_types import BarSeries, DataLakeError
from .io import dataset_lock
from .mart_benchmark import benchmark_marks
from .mart_candles import candle_series, project_candle_rows
from .mart_manifest import MartSignature, mart_signature, verify_mart
from .mart_ruonia import RUONIA_TABLE


def _rows(table: pa.Table) -> list[dict[str, Any]]:
    return cast("list[dict[str, Any]]", cast(Any, table).to_pylist())


def _ranges(
    records: Iterable[dict[str, Any]], name: str, table: pa.Table
) -> dict[str, tuple[int, int]]:
    result: dict[str, tuple[int, int]] = {}
    offset = 0
    for record in records:
        key, count = record[name], record["row_count"]
        if not isinstance(key, str) or key in result or not isinstance(count, int) or count < 0:
            raise DataLakeError("invalid mart row index")
        result[key] = (offset, count)
        offset += count
    if offset != table.num_rows:
        raise DataLakeError("mart row index differs from table")
    return result


def _restore_contract(row: dict[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for path in row["present_fields"]:
        original, target = row, result
        for key in path[:-1]:
            original = original[key]
            target = target.setdefault(key, {})
        value = original[path[-1]]
        target[path[-1]] = {} if isinstance(value, dict) else value
    return result


class MartReader:
    """Pin and verify a single generation; its data and cache remain immutable."""

    def __init__(self, root: Path, mart_path: Path | None = None) -> None:
        self.root = root.absolute()
        self.path = mart_path if mart_path is not None else self.root / "data/mart"
        with dataset_lock(self.root):
            self.manifest = verify_mart(self.path)
            try:
                self._tables = {
                    name: cast("pa.Table", cast(Any, pq.ParquetFile)(self.path / name).read())
                    for name in self.manifest["tables"]
                }
            except (OSError, pa.ArrowException) as exc:
                raise DataLakeError(f"cannot read mart table: {exc}") from exc
        self.digest: str = self.manifest["mart_sha256"]
        self.series: dict[str, dict[str, Any]] = {
            r["path"]: r for r in self.manifest["candle_series"]
        }
        self._cache: OrderedDict[tuple[Any, ...], Any] = OrderedDict()
        self._cache_lock = Lock()
        page_rows = _rows(self._tables["history-pages.parquet"])
        self._pages = {row["page"]: row for row in page_rows}
        self._candle_ranges = _ranges(
            self.manifest["candle_series"], "path", self._tables["candles.parquet"]
        )
        self._history_ranges = _ranges(page_rows, "page", self._tables["history.parquet"])

    def _table(self, name: str) -> pa.Table:
        return self._tables[name]

    def _candle_table(self, relative: str) -> pa.Table:
        return cast(
            "pa.Table",
            cast(Any, self._table("candles.parquet")).slice(*self._candle_ranges[relative]),
        )

    def _cached(self, key: tuple[Any, ...]) -> Any:
        with self._cache_lock:
            value = self._cache.get(key)
            if value is not None:
                self._cache.move_to_end(key)
            return value

    def _remember(self, key: tuple[Any, ...], value: Any) -> None:
        with self._cache_lock:
            self._cache[key] = value
            self._cache.move_to_end(key)
            while len(self._cache) > MARKET_STORE_CACHE_CAP:
                self._cache.popitem(last=False)

    def _relative(self, path: Path) -> str:
        try:
            return path.relative_to(self.root).as_posix() if path.is_absolute() else path.as_posix()
        except ValueError as exc:
            raise DataLakeError(f"candle path outside mart: {path}") from exc

    def has_path(self, path: Path) -> bool:
        return self._relative(path) in self.series

    def cache_key(self, path: Path) -> tuple[Any, ...]:
        return ("mart", self.digest, self._relative(path))

    def series_source(self, path: Path) -> tuple[str, str, dict[str, Any]]:
        relative = self._relative(path)
        record = self.series.get(relative)
        if record is None:
            raise DataLakeError(f"candle series not registered in mart: {relative}")
        meta = record["metadata"]
        return str(self.root / record["path"]), record["sha256"], meta

    def resolve_h1(self, secid: str) -> tuple[Path | None, dict[str, Any]]:
        """Resolve hourly source precedence inside this already verified generation."""
        candidates = (
            ("candles_screen", "data/w1/candles-screen"),
            ("candles", "data/w1/candles"),
            ("candles_1h", "data/w1/candles/1h"),
        )
        paths = [(name, f"{folder}/{secid}_1h.json") for name, folder in candidates]
        expected = [path for _, path in paths]
        for name, relative in paths:
            if self.has_path(Path(relative)):
                return self.root / relative, {
                    "source": name,
                    "expected_paths": expected,
                    "found_at": relative,
                    "code": "ok",
                }
        return None, {
            "source": None,
            "expected_paths": expected,
            "found_at": None,
            "code": "no_local_file",
        }

    def source_available(self, path: Path) -> bool:
        relative = self._relative(path)
        return relative in self.series or relative in {
            "data/benchmark/lqdt-lineage.json",
            "data/w1/current-intake.json",
            "data/w1/historical-contracts.json",
        }

    def read(self, path: Path, *, columns: Iterable[str] | None = None) -> BarSeries:
        relative = self._relative(path)
        record = self.series.get(relative)
        if record is None:
            raise DataLakeError(f"candle series not registered in mart: {relative}")
        requested = None if columns is None else tuple(columns)
        key = ("candles", relative, requested)
        cached: BarSeries | None = self._cached(key)
        if cached is not None:
            return cached
        table = self._candle_table(relative)
        if requested is None:
            result = candle_series(self.root, record, _rows(table), self.digest)
        else:
            result = candle_series(
                self.root,
                record,
                project_candle_rows(table, requested),
                self.digest,
                projected=requested,
            )
        self._remember(key, result)
        return result

    def history_pages(self) -> list[dict[str, Any]]:
        return list(self._pages.values())

    def candle_columns(self, path: Path, names: tuple[str, ...]) -> dict[str, list[Any]]:
        """Return raw column values for one series without building row dictionaries."""
        relative = self._relative(path)
        record = self.series.get(relative)
        if record is None:
            raise DataLakeError(f"candle series not registered in mart: {relative}")
        key = ("columns", relative, names)
        cached: dict[str, list[Any]] | None = self._cached(key)
        if cached is not None:
            return cached
        table = self._candle_table(relative)
        values = {name: table.column(name).to_pylist() for name in names}
        self._remember(key, values)
        return values

    def history_rows(self, page: str) -> list[dict[str, Any]]:
        key = ("history", page)
        cached: list[dict[str, Any]] | None = self._cached(key)
        if cached is not None:
            return cached
        record = self._pages.get(page)
        if record is None:
            raise DataLakeError(f"history page not registered in mart: {page}")
        wanted = [str(name) for name in record["columns"]]
        table = cast(
            "pa.Table",
            cast(Any, self._table("history.parquet")).slice(*self._history_ranges[page]),
        )
        if any(name not in table.column_names for name in wanted):
            raise DataLakeError(f"history page columns missing from mart: {page}")
        result = _rows(cast(Any, table).select(wanted))
        self._remember(key, result)
        return result

    def contracts(self) -> list[dict[str, Any]]:
        return [_restore_contract(row) for row in _rows(self._table("contracts.parquet"))]

    def require_ruonia(self) -> None:
        """Fail closed for old generations and explicitly absent source data."""
        if RUONIA_TABLE not in self._tables:
            raise DataLakeError("mart lacks RUONIA snapshot; run build-mart")
        if self.manifest["ruonia_input_sha256"] is None:
            raise DataLakeError("RUONIA is absent from the data mart")

    def ruonia_rates(self) -> tuple[list[str], dict[str, float]]:
        """Read rates only from the validated generation, never a mutable source file."""
        self.require_ruonia()
        rates = {
            str(row["date"]): float(row["rate"]) / 100 for row in _rows(self._table(RUONIA_TABLE))
        }
        return sorted(rates), rates

    def benchmark_rows(self) -> list[dict[str, Any]]:
        """Return benchmark rows from the verified, pinned table."""
        return _rows(self._table("benchmark.parquet"))

    def benchmark_marks(self) -> tuple[list[str], dict[str, float]]:
        return benchmark_marks(self._table("benchmark.parquet"))


_SHARED_READERS: OrderedDict[tuple[str, MartSignature], MartReader] = OrderedDict()
_SHARED_READER_LIMIT = 8
_SHARED_LOCK = Lock()


def acquire_mart_reader(root: Path) -> MartReader | None:
    """Return the shared reader for the current generation, or None without a mart.

    Every reuse is gated by a fresh ``mart_signature`` revalidation: a reader is
    shared only while the generation under ``data/mart`` is byte-identical to the
    one it was verified against. Verified readers for other generations are
    dropped once the bounded cache fills.
    """
    root = root.resolve()
    if not root.is_dir():
        return None
    with dataset_lock(root):
        signature = mart_signature(root / "data/mart")
        if signature is None:
            return None
        key = (str(root), signature)
        with _SHARED_LOCK:
            reader = _SHARED_READERS.get(key)
            if reader is not None:
                _SHARED_READERS.move_to_end(key)
                return reader
        reader = MartReader(root)
        with _SHARED_LOCK:
            existing = _SHARED_READERS.get(key)
            if existing is not None:
                _SHARED_READERS.move_to_end(key)
                return existing
            _SHARED_READERS[key] = reader
            while len(_SHARED_READERS) > _SHARED_READER_LIMIT:
                _SHARED_READERS.popitem(last=False)
        return reader
