"""Epoch, request, endpoint and persistence boundaries for proof results."""

import sqlite3
from pathlib import Path

import pytest

from moex_spread_lab.proof.cache.proof_result_cache import ProofResultCache

DATA = "a" * 64
MATH = "b" * 64


def test_cache_is_keyed_by_both_epochs_request_and_endpoint(tmp_path: Path) -> None:
    path = tmp_path / "cache.sqlite"
    cache = ProofResultCache(path)
    request = {"selection": {"pair": "A/B"}, "include_plateau": False, "settings": {"seed": 3}}
    cache.set(DATA, MATH, request, "/api/proof/run", {"run_id": "123"})
    reloaded = ProofResultCache(path)
    assert reloaded.get(DATA, MATH, request, "/api/proof/run") == {"run_id": "123"}
    assert reloaded.get("c" * 64, MATH, request, "/api/proof/run") is None
    assert reloaded.get(DATA, "d" * 64, request, "/api/proof/run") is None
    assert reloaded.get(DATA, MATH, {**request, "include_plateau": True}, "/api/proof/run") is None
    assert reloaded.get(DATA, MATH, {**request, "settings": {"seed": 4}}, "/api/proof/run") is None
    assert reloaded.get(DATA, MATH, request, "/api/proof/windows") is None


def test_rejects_untrusted_or_missing_epoch(tmp_path: Path) -> None:
    cache = ProofResultCache(tmp_path / "cache.sqlite")
    for data, math in (("", MATH), (DATA, "unknown"), ("A" * 64, MATH)):
        with pytest.raises(ValueError, match="validated SHA-256"):
            cache.get(data, math, {}, "/api/proof/run")
        with pytest.raises(ValueError, match="validated SHA-256"):
            cache.set(data, math, {}, "/api/proof/run", {})


def test_corruption_is_a_miss_and_retention_is_bounded(tmp_path: Path) -> None:
    path = tmp_path / "cache.sqlite"
    cache = ProofResultCache(path, max_entries=2)
    for n in range(3):
        cache.set(DATA, MATH, {"n": n}, "/api/proof/run", {"n": n})
    assert cache.get(DATA, MATH, {"n": 0}, "/api/proof/run") is None
    assert cache.get(DATA, MATH, {"n": 2}, "/api/proof/run") == {"n": 2}
    with sqlite3.connect(path) as conn:
        conn.execute("UPDATE cache SET payload='not json'")
    assert cache.get(DATA, MATH, {"n": 2}, "/api/proof/run") is None


def test_valid_json_tampering_is_a_miss(tmp_path: Path) -> None:
    path = tmp_path / "cache.sqlite"
    cache = ProofResultCache(path)
    cache.set(DATA, MATH, {}, "/api/proof/run", {"run_id": "original"})
    with sqlite3.connect(path) as conn:
        conn.execute("UPDATE cache SET payload=?", ('{"run_id":"tampered"}',))
    assert cache.get(DATA, MATH, {}, "/api/proof/run") is None


def test_existing_unhashed_rows_are_never_trusted(tmp_path: Path) -> None:
    path = tmp_path / "cache.sqlite"
    with sqlite3.connect(path) as conn:
        conn.execute(
            "CREATE TABLE cache (mart_sha256 TEXT, math_code_digest TEXT, "
            "request_hash TEXT, endpoint TEXT, payload TEXT, epoch TEXT, created_at REAL, "
            "PRIMARY KEY (mart_sha256, math_code_digest, request_hash, endpoint))"
        )
        key = ProofResultCache._key(DATA, MATH, {})
        conn.execute(
            "INSERT INTO cache VALUES (?, ?, ?, ?, ?, ?, ?)",
            (DATA, MATH, key, "/api/proof/run", '{"run_id":"old"}', DATA, 1.0),
        )
    cache = ProofResultCache(path)
    assert cache.get(DATA, MATH, {}, "/api/proof/run") is None
    cache.set(DATA, MATH, {}, "/api/proof/run", {"run_id": "new"})
    assert cache.get(DATA, MATH, {}, "/api/proof/run") == {"run_id": "new"}


def test_encoded_hits_validate_json_even_if_digest_was_updated(tmp_path: Path) -> None:
    from moex_spread_lab.core.w0 import sha256_bytes

    path = tmp_path / "cache.sqlite"
    cache = ProofResultCache(path)
    cache.set(DATA, MATH, {}, "run", {"run_id": "valid"})
    hit = cache.get_encoded(DATA, MATH, {}, "run")
    assert hit is not None and hit.raw == b'{"run_id":"valid"}'
    for invalid in ('{"missing":', "[1,2,3]", "null"):
        with sqlite3.connect(path) as conn:
            conn.execute(
                "UPDATE cache SET payload=?, payload_sha256=?",
                (
                    invalid,
                    sha256_bytes(invalid.encode()),
                ),
            )
        assert cache.get_encoded(DATA, MATH, {}, "run") is None
