"""Persistent proof results isolated by validated data and calculation epochs."""

from __future__ import annotations

import json
import re
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from moex_spread_lab.core.constants import PROOF_CACHE_MAX_ENTRIES
from moex_spread_lab.core.derived_cache import canonical_bytes, sha256_bytes

_DIGEST = re.compile(r"[0-9a-f]{64}\Z")


@dataclass(frozen=True, slots=True)
class CachedJSON:
    """An integrity-checked, valid JSON object ready for transport."""

    raw: bytes


class ProofResultCache:
    """SQLite WAL cache. Callers must include effective settings in the request key."""

    def __init__(self, db_path: Path, max_entries: int = PROOF_CACHE_MAX_ENTRIES) -> None:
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

    def get_encoded(
        self, mart_sha256: str, math_code_digest: str, request: dict[str, Any], endpoint: str
    ) -> CachedJSON | None:
        key = self._key(mart_sha256, math_code_digest, request)
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            row = conn.execute(
                "SELECT CAST(payload AS BLOB), epoch, payload_sha256, "
                "CASE WHEN json_valid(payload) THEN json_type(payload) ELSE NULL END "
                "FROM cache WHERE mart_sha256=? AND math_code_digest=? "
                "AND request_hash=? AND endpoint=?",
                (mart_sha256, math_code_digest, key, endpoint),
            ).fetchone()
        if row is None or row[1] != mart_sha256 or row[3] != "object":
            return None
        raw = row[0]
        if not isinstance(raw, bytes) or sha256_bytes(raw) != row[2]:
            return None
        return CachedJSON(raw)

    def get(
        self, mart_sha256: str, math_code_digest: str, request: dict[str, Any], endpoint: str
    ) -> dict[str, Any] | None:
        cached = self.get_encoded(mart_sha256, math_code_digest, request, endpoint)
        if cached is None:
            return None
        try:
            payload: object = json.loads(cached.raw)
        except (UnicodeError, ValueError):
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
