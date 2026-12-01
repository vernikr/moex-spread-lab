"""Calendar history batches pin one verified generation without weakening integrity."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from functools import partial

import pytest

from moex_spread_lab.data.lake.bar_types import DataLakeError
from moex_spread_lab.data.lake.io import dataset_lock
from moex_spread_lab.strategies import mart_sources
from moex_spread_lab.strategies.calendar import loaders
from moex_spread_lab.strategies.calendar.contracts import HISTORY_FROM
from test_windows_catalog_store import _setup_published_workspace


def test_calendar_batch_matches_individual_histories(tmp_path, monkeypatch):
    _setup_published_workspace(tmp_path)
    directory = tmp_path / "data/spread-history-cache"
    till = loaders.cached_till_date(directory)
    assert till
    actual = loaders.fetch_inputs(directory, ("SR",), till, opener=loaders._offline)
    assert actual

    @contextmanager
    def individual(root):
        yield partial(mart_sources.mart_fetch_history, root)

    monkeypatch.setattr(loaders, "mart_history_batch", individual)
    assert loaders.fetch_inputs(directory, ("SR",), till, opener=loaders._offline) == actual


def test_batch_verifies_once_and_revalidates_next_context(tmp_path, monkeypatch):
    _setup_published_workspace(tmp_path)
    original = mart_sources.active_mart_index
    seen = []

    def tracked(root):
        seen.append(root)
        return original(root)

    monkeypatch.setattr(mart_sources, "active_mart_index", tracked)
    directory = tmp_path / "data/spread-history-cache"
    till = loaders.cached_till_date(directory)
    seen.clear()
    with mart_sources.mart_history_batch(tmp_path) as read:
        # A shared lock must remain held throughout the batch, not only acquisition.
        with (
            pytest.raises(RuntimeError, match="cannot upgrade"),
            dataset_lock(tmp_path, exclusive=True),
        ):
            pass
        for _ in range(3):
            with pytest.raises(mart_sources.IssHistoryError, match="missing or unverified"):
                read(directory, "MISSING", HISTORY_FROM, till)
        with (
            ThreadPoolExecutor(max_workers=1) as pool,
            pytest.raises(RuntimeError, match="owning context"),
        ):
            pool.submit(read, directory, "MISSING", HISTORY_FROM, till).result()
    assert len(seen) == 1
    with pytest.raises(RuntimeError, match="owning context"):
        read(directory, "MISSING", HISTORY_FROM, till)
    (tmp_path / "data/mart/history.parquet").write_bytes(b"corrupt")
    with pytest.raises(DataLakeError), mart_sources.mart_history_batch(tmp_path):
        pass
    assert len(seen) == 2


def test_absent_mart_preserves_fallback_and_context_lifetime(tmp_path):
    with mart_sources.mart_history_batch(tmp_path) as read:
        assert read(tmp_path, "X", "2026-01-01", "2026-01-02") is None
    with pytest.raises(RuntimeError, match="owning context"):
        read(tmp_path, "X", "2026-01-01", "2026-01-02")


def test_exception_closes_batch(tmp_path):
    with (
        pytest.raises(ValueError, match="caller failed"),
        mart_sources.mart_history_batch(None) as read,
    ):
        raise ValueError("caller failed")
    with pytest.raises(RuntimeError, match="owning context"):
        read(tmp_path, "X", "2026-01-01", "2026-01-02")
