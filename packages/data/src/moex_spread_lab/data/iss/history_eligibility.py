"""Eligibility signatures for consumers caching results derived from ISS history pages."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, cast
from urllib.parse import parse_qs, urlsplit

from . import iss_http


def _page_is_eligible(
    page: dict[str, Any], till_date: str | None = None, *, now: datetime | None = None
) -> bool:
    if till_date is None:
        url = page.get("url")
        if not isinstance(url, str):
            return False
        try:
            values = parse_qs(urlsplit(url).query).get("till", [])
        except ValueError:
            return False
        if len(values) != 1:
            return False
        till_date = values[0]
    return iss_http.cache_page_is_eligible(page, till_date, now=now)


def history_page_is_eligible(path: Path, till_date: str | None = None) -> bool:
    """Check the same eligibility as the history page reader, without network access."""
    page = iss_http.read_history_cache_page(path)
    return page is not None and _page_is_eligible(page, till_date)


@dataclass(frozen=True)
class HistoryPageSnapshot:
    path: Path
    sha256: str
    page: dict[str, Any]
    eligible: bool


def iter_history_page_snapshots(directories: Iterable[Path]) -> Iterator[HistoryPageSnapshot]:
    """Read each page once and evaluate it against one publication-time clock.

    Invalid JSON and inaccessible files raise rather than publishing a partial snapshot.
    """
    now = datetime.fromisoformat(iss_http.cache_timestamp())
    for directory in directories:
        for path in sorted(directory.glob("*.json")):
            raw = path.read_bytes()
            value: object = json.loads(raw)
            if not isinstance(value, dict):
                raise ValueError(f"history cache page is not an object: {path}")
            page = cast("dict[str, Any]", value)
            yield HistoryPageSnapshot(
                path, hashlib.sha256(raw).hexdigest(), page, _page_is_eligible(page, now=now)
            )


def history_eligibility_signature(directories: Iterable[Path]) -> str:
    """Hash eligibility states, including changes caused by clock skew or date rollover.

    File-content changes are still covered by each consumer's existing fingerprint.
    """
    digest = hashlib.sha256()
    for directory in directories:
        digest.update(str(directory).encode())
        digest.update(b"\0")
        try:
            files = sorted(directory.glob("*.json"))
            for path in files:
                digest.update(path.name.encode())
                digest.update(b"\1" if history_page_is_eligible(path) else b"\0")
                digest.update(b"\0")
        except OSError:
            # A directory we cannot examine must not reuse an earlier eligible snapshot.
            digest.update(b"inaccessible")
    return digest.hexdigest()
