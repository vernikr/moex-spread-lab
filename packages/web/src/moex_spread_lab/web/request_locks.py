"""Shared lock acquisition for fail-fast routes and cancellable wait routes."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

from moex_spread_lab.core.constants import REQUEST_LOCK_POLL_INTERVAL_S


@contextmanager
def acquire_request_lock(
    lock: Any, *, check_cancelled: Callable[[], None] | None = None
) -> Iterator[bool]:
    """Yield whether a lock was acquired; always release after a successful acquisition."""
    acquired = False
    try:
        if check_cancelled is None:
            acquired = lock.acquire(blocking=False)
        else:
            while not lock.acquire(timeout=REQUEST_LOCK_POLL_INTERVAL_S):
                check_cancelled()
            acquired = True
            check_cancelled()
        yield acquired
    finally:
        if acquired:
            lock.release()
