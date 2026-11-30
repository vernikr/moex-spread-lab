import sqlite3
import json
import os
import hashlib
import time
from typing import Dict, Any, Optional, Tuple

class ProofResultCache:
    """SQLite WAL proof cache store keyed by (mart_sha256, math_code_digest, request_hash)."""
    
    def __init__(self, db_path: str = "data/analytics/proof-cache.sqlite", max_entries: int = 10000):
        self.db_path = db_path
        self.max_entries = max_entries
        self._init_db()

    def _init_db(self):
        os.makedirs(os.path.dirname(self.db_path) or ".", exist_ok=True)
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS cache (
                    mart_sha256 TEXT,
                    math_code_digest TEXT,
                    request_hash TEXT,
                    endpoint TEXT,
                    payload TEXT,
                    epoch TEXT,
                    created_at REAL,
                    PRIMARY KEY (mart_sha256, math_code_digest, request_hash, endpoint)
                )
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_created ON cache(created_at)")
            conn.commit()

    def _make_key(self, mart_sha256: str, math_code_digest: str, request_dict: Dict[str, Any]) -> str:
        # Canonical request hash
        req_str = json.dumps(request_dict, sort_keys=True)
        req_hash = hashlib.sha256(req_str.encode()).hexdigest()
        return req_hash

    def get(self, mart_sha256: str, math_code_digest: str, request_dict: Dict[str, Any], endpoint: str) -> Optional[Tuple[Dict[str, Any], str]]:
        req_hash = self._make_key(mart_sha256, math_code_digest, request_dict)
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT payload, epoch FROM cache 
                WHERE mart_sha256=? AND math_code_digest=? AND request_hash=? AND endpoint=?
            """, (mart_sha256, math_code_digest, req_hash, endpoint))
            row = cursor.fetchone()
            if row:
                return json.loads(row[0]), row[1]
        return None, None

    def set(self, mart_sha256: str, math_code_digest: str, request_dict: Dict[str, Any], endpoint: str, payload: Dict[str, Any], epoch: str):
        req_hash = self._make_key(mart_sha256, math_code_digest, request_dict)
        payload_str = json.dumps(payload)
        now = time.time()
        
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("""
                INSERT OR REPLACE INTO cache (mart_sha256, math_code_digest, request_hash, endpoint, payload, epoch, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (mart_sha256, math_code_digest, req_hash, endpoint, payload_str, epoch, now))
            
            # Retention pruning
            cursor = conn.cursor()
            cursor.execute("SELECT COUNT(*) FROM cache")
            count = cursor.fetchone()[0]
            if count > self.max_entries:
                cursor.execute("DELETE FROM cache WHERE created_at IN (SELECT created_at FROM cache ORDER BY created_at ASC LIMIT ?)", (count - self.max_entries,))
            conn.commit()

    def clear_epoch(self, old_epoch: str):
        """Invalidate entries for a specific epoch."""
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("DELETE FROM cache WHERE epoch=?", (old_epoch,))
            conn.commit()
