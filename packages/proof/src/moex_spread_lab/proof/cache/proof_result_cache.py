"""Persistent proof results isolated by validated data and calculation epochs."""

from __future__ import annotations

import json
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Any, cast

from moex_spread_lab.core.derived_cache import canonical_bytes, sha256_bytes

_DIGEST = re.compile(r"[0-9a-f]{64}\Z")


class ProofResultCache:
    """SQLite WAL cache. Callers must include effective settings in the request key."""

    def __init__(self, db_path: Path, max_entries: int = 10_000) -> None:
        self.db_path = db_path
        self.max_entries = max(1, max_entries)
        db_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(db_path)) as conn, conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("""CREATE TABLE IF NOT EXISTS cache (
                mart_sha256 TEXT NOT NULL,
                math_code_digest TEXT NOT NULL,
                request_hash TEXT NOT NULL,
                endpoint TEXT NOT NULL,
                payload TEXT NOT NULL,
                epoch TEXT NOT NULL,
                created_at REAL NOT NULL,
                PRIMARY KEY (mart_sha256, math_code_digest, request_hash, endpoint)
            )""")
            columns = {row[1] for row in conn.execute("PRAGMA table_info(cache)")}
            if "payload_sha256" not in columns:
                conn.execute("ALTER TABLE cache ADD COLUMN payload_sha256 TEXT")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_created ON cache(created_at)")

    @staticmethod
    def _key(mart_sha256: str, math_code_digest: str, request: dict[str, Any]) -> str:
        if not _DIGEST.fullmatch(mart_sha256) or not _DIGEST.fullmatch(math_code_digest):
            raise ValueError("proof cache requires validated SHA-256 data and math epochs")
        return sha256_bytes(canonical_bytes(request))

    def get(
        self, mart_sha256: str, math_code_digest: str, request: dict[str, Any], endpoint: str
    ) -> dict[str, Any] | None:
        key = self._key(mart_sha256, math_code_digest, request)
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            row = conn.execute(
                "SELECT payload, epoch, payload_sha256 FROM cache WHERE mart_sha256=? AND math_code_digest=? "
                "AND request_hash=? AND endpoint=?",
                (mart_sha256, math_code_digest, key, endpoint),
            ).fetchone()
        if row is None or row[1] != mart_sha256 or not isinstance(row[0], str):
            return None
        if sha256_bytes(row[0].encode("utf-8")) != row[2]:
            return None
        try:
            payload = json.loads(row[0])
        except (TypeError, ValueError):
            return None
        return cast("dict[str, Any]", payload) if isinstance(payload, dict) else None

    def set(
        self,
        mart_sha256: str,
        math_code_digest: str,
        request: dict[str, Any],
        endpoint: str,
        payload: dict[str, Any],
    ) -> None:
        key = self._key(mart_sha256, math_code_digest, request)
        encoded = canonical_bytes(payload).decode("utf-8")
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            conn.execute(
                "INSERT OR REPLACE INTO cache "
                "(mart_sha256, math_code_digest, request_hash, endpoint, payload, epoch, "
                "created_at, payload_sha256) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    mart_sha256,
                    math_code_digest,
                    key,
                    endpoint,
                    encoded,
                    mart_sha256,
                    time.time(),
                    sha256_bytes(encoded.encode("utf-8")),
                ),
            )
            conn.execute(
                "DELETE FROM cache WHERE rowid IN (SELECT rowid FROM cache "
                "ORDER BY created_at DESC, rowid DESC LIMIT -1 OFFSET ?)",
                (self.max_entries,),
            )
