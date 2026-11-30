from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime

import pytest


def test_history_page_snapshot_reads_once_and_uses_one_clock(tmp_path, monkeypatch):
    from moex_spread_lab.data.iss import iss_http
    from moex_spread_lab.data.iss.history_eligibility import iter_history_page_snapshots

    now = datetime(2026, 11, 28, 12, tzinfo=UTC)
    clock_calls = []
    monkeypatch.setattr(iss_http, "_cache_now", lambda: clock_calls.append(1) or now)
    for name in ("b", "a"):
        (tmp_path / f"{name}.json").write_text(
            json.dumps(
                {
                    "url": iss_http.history_url("TEST", "2026-01-01", "2026-01-02", 0),
                    "cached_at": now.isoformat(),
                    "payload": {"history": {"data": []}},
                }
            )
        )
    pages = list(iter_history_page_snapshots([tmp_path]))
    assert [page.path.name for page in pages] == ["a.json", "b.json"]
    assert all(page.eligible for page in pages)
    assert all(page.sha256 == hashlib.sha256(page.path.read_bytes()).hexdigest() for page in pages)
    assert clock_calls == [1]


def test_history_page_snapshot_fails_on_corrupt_input(tmp_path):
    from moex_spread_lab.data.iss.history_eligibility import iter_history_page_snapshots

    (tmp_path / "bad.json").write_text("{")
    with pytest.raises(json.JSONDecodeError):
        list(iter_history_page_snapshots([tmp_path]))
