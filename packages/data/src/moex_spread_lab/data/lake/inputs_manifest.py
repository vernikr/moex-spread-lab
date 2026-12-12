"""Offline inputs coverage manifest (msl.inputs-manifest.v1)."""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from moex_spread_lab.core.w0 import (
    canonical_bytes,
    sha256_bytes,
    validate_contract_terms,
)
from moex_spread_lab.data import universe as _universe

from .bar_types import DataLakeError, resolve_h1_source
from .candle_verification import CandleProof, prove_candle_file
from .contract_refresh import read_terms
from .io import atomic_write_json

if TYPE_CHECKING:
    from .mart_reader import MartReader

INPUTS_MANIFEST_SCHEMA = "msl.inputs-manifest.v1"
MANIFEST_RELATIVE_PATH = "data/inputs-manifest.json"
VALID_STATUSES = frozenset({"complete", "usable", "partial", "absent", "not_applicable"})


def manifest_path(root: Path) -> Path:
    resolved = root.resolve()
    generation = resolved / "data/w1/inputs-manifest.json"
    return generation if generation.is_file() else resolved / MANIFEST_RELATIVE_PATH


def load_contracts(root: Path) -> dict[str, dict[str, Any]]:
    instruments: dict[str, dict[str, Any]] = {}
    for rel in ("data/w1/historical-contracts.json", "data/w1/current-intake.json"):
        path = root / rel
        try:
            payload: object = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(payload, dict):
            continue
        rows = cast(dict[str, Any], payload).get("instruments")
        if not isinstance(rows, list):
            continue
        for raw_row in cast(list[Any], rows):
            if not isinstance(raw_row, dict):
                continue
            row = cast(dict[str, Any], raw_row)
            secid = row.get("secid")
            if secid:
                instruments[str(secid)] = row
    return instruments


def pair_window(
    pair: dict[str, str], instruments: dict[str, dict[str, Any]], as_of: str | None
) -> tuple[str, str, str | None]:
    # With a known leg expiry the static window end is not a ceiling (#459): the
    # pair is bounded by its expiries and the explicit `as_of` horizon (default
    # today). Without one, the static end keeps the window deterministic.
    start, static_end = _universe.HISTORY_WINDOWS.get(pair["pair_id"], ("", ""))
    expiries = [str(instruments.get(pair[leg], {}).get("expiry") or "") for leg in ("near", "far")]
    starts = [
        str(instruments.get(pair[leg], {}).get("start_date") or "") for leg in ("near", "far")
    ]
    start = max([start, *starts])
    ceiling = "" if any(expiries) else static_end
    ends = [value for value in (ceiling, *expiries, as_of or date.today().isoformat()) if value]
    return start, min(ends) if ends else "", min(filter(None, expiries), default=None)


def classify_segment(
    expiry: str | None,
    window_from: str,
    window_till: str,
    *,
    trading_days: set[str] | None = None,
) -> str:
    """Expiry only excludes windows entirely after the instrument's trading life."""
    if window_from and window_till and window_from > window_till:
        return "not_applicable"
    if expiry and window_from and expiry < window_from:
        return "not_applicable"
    if trading_days is not None and not any(
        window_from <= day <= window_till for day in trading_days
    ):
        return "not_applicable"
    return "applicable"


def resolve_candle_source(root: Path, secid: str, timeframe: str) -> Path | None:
    if timeframe == "1h":
        path, _ = resolve_h1_source(root, secid)
        return path
    for folder in ("data/w1/candles-screen", "data/w1/candles"):
        candidate = root / folder / f"{secid}_{timeframe}.json"
        if candidate.is_file():
            return candidate
    return None


def _candle_dates(payload: object) -> set[str]:
    if not isinstance(payload, dict):
        return set()
    rows = cast(dict[str, Any], payload).get("rows")
    if not isinstance(rows, list):
        return set()
    dates: set[str] = set()
    for raw_row in cast(list[Any], rows):
        if not isinstance(raw_row, dict):
            continue
        row = cast(dict[str, Any], raw_row)
        if row.get("begin") and row.get("close") is not None:
            dates.add(str(row["begin"]))
    return dates


_UTF8_BOM = b"\xef\xbb\xbf"


class _LegFiles:
    """Per-build memo: each shared candle file is read, hashed, parsed and proven once.

    A perpetual leg such as `CNYRUBF_1d.json` backs dozens of pairs; re-reading it
    per pair dominated manifest time (#466). Results equal the uncached helpers'
    (UTF-8 text parse for dates, SHA-256 of the bytes, `prove_candle_file`).
    """

    def __init__(self) -> None:
        self._coverage: dict[Path, tuple[frozenset[str], str]] = {}
        self._documents: dict[Path, tuple[object, object]] = {}
        self._proofs: dict[tuple[Path, str, str], CandleProof | None] = {}

    def _document(self, path: Path) -> tuple[object, object]:
        """`(text_payload, bytes_payload)`; an `Exception` marks a parse failure."""
        if path not in self._documents:
            raw = path.read_bytes()
            try:
                text: object = json.loads(raw.decode("utf-8"))
            except ValueError as exc:
                text = exc
            # `json.loads(bytes)` also accepts a BOM or UTF-16/32; parse those separately.
            binary: object = text
            if isinstance(text, ValueError) or raw.startswith(_UTF8_BOM):
                try:
                    binary = json.loads(raw)
                except ValueError as exc:
                    binary = exc
            self._documents[path] = text, binary
            self._coverage[path] = (
                frozenset(() if isinstance(text, ValueError) else _candle_dates(text)),
                sha256_bytes(raw),
            )
        return self._documents[path]

    def coverage(self, path: Path) -> tuple[frozenset[str], str]:
        if path not in self._coverage:
            self._document(path)
        return self._coverage[path]

    def proof(self, path: Path, secid: str, timeframe: str) -> CandleProof | None:
        key = (path, secid, timeframe)
        if key not in self._proofs:
            try:
                payload = self._document(path)[1]
                if isinstance(payload, ValueError):
                    raise payload
                self._proofs[key] = prove_candle_file(payload, secid=secid, timeframe=timeframe)
            except (OSError, ValueError):
                self._proofs[key] = None
            # Coverage and proof are memoized; drop the parsed rows to bound memory.
            self._documents.pop(path, None)
        return self._proofs[key]


def _missing_pair_entry(
    pair: dict[str, str],
    timeframe: str,
    expiry: str | None,
    status: str,
    reason_code: str,
) -> dict[str, Any]:
    return {
        "pair_id": pair["pair_id"],
        "near": pair["near"],
        "far": pair["far"],
        "timeframe": timeframe,
        "from": None,
        "till": None,
        "rows": 0,
        "sha256": None,
        "status": status,
        "reason_code": reason_code,
        "expiry": expiry,
    }


def _proof_status(
    legs: tuple[tuple[str, Path], ...], timeframe: str, start: str, end: str, files: _LegFiles
) -> tuple[bool, str]:
    """Retrieval and daily-session status under the shared candle verification rule."""
    proofs = [files.proof(path, secid, timeframe) for secid, path in legs]
    retrieved = all(proof is not None and proof.covers(start, end) for proof in proofs)
    if timeframe != "1d":
        return retrieved, "not_assessed"
    compared = retrieved and all(proof is not None and proof.sessions for proof in proofs)
    return retrieved, "compared_source_inventories" if compared else "unverified"


def _pair_tf_entry(
    root: Path,
    pair: dict[str, str],
    timeframe: str,
    instruments: dict[str, dict[str, Any]],
    *,
    files: _LegFiles,
    as_of: str | None = None,
    trading_days: set[str] | None = None,
) -> dict[str, Any]:
    pair_id, near, far = pair["pair_id"], pair["near"], pair["far"]
    win_from, win_till, expiry = pair_window(pair, instruments, as_of)
    if classify_segment(expiry, win_from, win_till, trading_days=trading_days) == "not_applicable":
        return _missing_pair_entry(pair, timeframe, expiry, "not_applicable", "not_applicable")
    near_path = resolve_candle_source(root, near, timeframe)
    far_path = resolve_candle_source(root, far, timeframe)
    if near_path is None or far_path is None:
        status = "partial" if (near_path is not None or far_path is not None) else "absent"
        code = "h1_outside_known_paths" if timeframe == "1h" else "no_local_file"
        return _missing_pair_entry(pair, timeframe, expiry, status, code)
    try:
        near_dates, near_sha = files.coverage(near_path)
        far_dates, far_sha = files.coverage(far_path)
    except (OSError, DataLakeError):
        return _missing_pair_entry(pair, timeframe, expiry, "absent", "invalid_data")
    common = {stamp for stamp in near_dates & far_dates if win_from <= stamp[:10] <= win_till}
    h_from = min(common)[:10] if common else None
    h_till = max(common)[:10] if common else None
    digest = sha256_bytes(canonical_bytes({"near": near_sha, "far": far_sha}))
    usable = len(common) >= 2
    retrieved, sessions = _proof_status(
        ((near, near_path), (far, far_path)), timeframe, win_from, win_till, files
    )
    status, code = (
        ("partial", "few_observations")
        if not usable
        else ("usable", "ok" if retrieved else "candle_retrieval_unverified")
    )
    return {
        "pair_id": pair_id,
        "near": near,
        "far": far,
        "timeframe": timeframe,
        "from": h_from,
        "till": h_till,
        "rows": len(common),
        "sha256": digest,
        "status": status,
        "observations": "usable" if usable else "insufficient",
        "retrieval": "verified" if retrieved else "unverified",
        "session_gaps": sessions,
        "reason_code": code,
        "expiry": expiry,
    }


def _summarize_manifest(
    pairs_map: dict[str, dict[str, dict[str, Any]]],
    *,
    timeframe: str = "1d",
) -> dict[str, Any]:
    pairs_total = 0
    pairs_ready = 0
    h1_tills: list[str] = []
    missing_by_code: dict[str, int] = {}
    for tf_map in pairs_map.values():
        h1_entry = tf_map.get("1h")
        if h1_entry and isinstance(h1_entry.get("till"), str):
            h1_tills.append(str(h1_entry["till"]))
        entry = tf_map.get(timeframe)
        if entry is None or entry["status"] == "not_applicable":
            continue
        pairs_total += 1
        if entry["status"] in {"complete", "usable"}:
            pairs_ready += 1
        else:
            code = str(entry.get("reason_code") or "unknown")
            missing_by_code[code] = missing_by_code.get(code, 0) + 1
    return {
        "pairs_total": pairs_total,
        "pairs_ready": pairs_ready,
        "h1_till": max(h1_tills) if h1_tills else None,
        "missing_by_code": dict(sorted(missing_by_code.items())),
    }


def build_inputs_manifest(
    root: Path,
    *,
    registry: Sequence[dict[str, str]] = _universe.PAIRS,
    timeframes: Sequence[str] = ("1d", "1h"),
    generated_at: str = "",
    as_of: str | None = None,
    trading_days: set[str] | None = None,
) -> dict[str, Any]:
    """Build a deterministic, offline coverage manifest from local files and contract book."""
    resolved = root.resolve()
    instruments = load_contracts(resolved)
    files = _LegFiles()
    pairs_map: dict[str, dict[str, dict[str, Any]]] = {}
    for pair in sorted(registry, key=lambda item: item["pair_id"]):
        pid = pair["pair_id"]
        pairs_map[pid] = {
            tf: _pair_tf_entry(
                resolved,
                pair,
                tf,
                instruments,
                as_of=as_of,
                trading_days=trading_days,
                files=files,
            )
            for tf in timeframes
        }
    body: dict[str, Any] = {
        "schema_version": INPUTS_MANIFEST_SCHEMA,
        "generated_at": generated_at,
        "contracts_sha256": sha256_bytes(canonical_bytes(instruments)),
        "pairs": pairs_map,
        "summary": _summarize_manifest(pairs_map),
    }
    manifest_sha = sha256_bytes(canonical_bytes(body))
    return {**body, "manifest_sha256": manifest_sha}


def write_inputs_manifest(
    root: Path,
    *,
    registry: Sequence[dict[str, str]] = _universe.PAIRS,
    timeframes: Sequence[str] = ("1d", "1h"),
    generated_at: str = "",
    as_of: str | None = None,
) -> dict[str, Any]:
    target = manifest_path(root)
    active_manifest = root.resolve() / "data/w1/inputs-manifest.json"
    if target == active_manifest:
        raise DataLakeError(
            "the active inputs manifest is published only with a complete data/w1 generation"
        )
    payload = build_inputs_manifest(
        root,
        registry=registry,
        timeframes=timeframes,
        generated_at=generated_at,
        as_of=as_of,
    )
    atomic_write_json(target, payload)
    return payload


def read_inputs_manifest(root: Path) -> dict[str, Any] | None:
    path = manifest_path(root)
    try:
        raw: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    data = cast(dict[str, Any], raw)
    if data.get("schema_version") != INPUTS_MANIFEST_SCHEMA:
        return None
    return data


def _missing_terms_for(manifest: dict[str, Any], terms: dict[str, dict[str, Any]]) -> list[str]:
    secids = {
        entry[leg]
        for tfs in manifest.get("pairs", {}).values()
        for entry in tfs.values()
        if entry.get("status") != "not_applicable"
        for leg in ("near", "far")
    }
    missing: list[str] = []
    for secid in sorted(secids):
        try:
            validate_contract_terms(secid, terms.get(secid))
        except ValueError:
            missing.append(secid)
    return missing


def _missing_terms(root: Path, manifest: dict[str, Any]) -> list[str]:
    try:
        terms = read_terms(root)
    except (OSError, ValueError, KeyError, TypeError):
        terms = {}
    return _missing_terms_for(manifest, terms)


def coverage_health_from_mart(
    root: Path, mart: MartReader, *, timeframe: str = "1d"
) -> dict[str, Any]:
    """Summarize only the manifest bound to the active verified mart generation."""
    manifest = read_inputs_manifest(root)
    if manifest is None:
        raise DataLakeError("active mart inputs manifest is missing")
    digest = manifest.get("manifest_sha256")
    body = {key: value for key, value in manifest.items() if key != "manifest_sha256"}
    if digest != mart.provenance.inputs_manifest_sha256 or digest != sha256_bytes(
        canonical_bytes(body)
    ):
        raise DataLakeError("active mart inputs manifest does not match the verified generation")
    terms = {row["secid"]: row for row in mart.contracts()}
    return {
        **_summarize_manifest(manifest.get("pairs", {}), timeframe=timeframe),
        "published": True,
        "manifest_sha256": digest,
        "contracts_missing": _missing_terms_for(manifest, terms),
    }


def coverage_health(root: Path, *, timeframe: str = "1d") -> dict[str, Any]:
    """Summarize the published manifest, or a local preview marked as unpublished.

    A preview has no published identity, so it reports `manifest_sha256: None`
    instead of the digest of a document that was never written.
    """
    published = read_inputs_manifest(root)
    manifest = published or build_inputs_manifest(root)
    summary = _summarize_manifest(manifest.get("pairs", {}), timeframe=timeframe)
    return {
        **summary,
        "published": published is not None,
        "manifest_sha256": published.get("manifest_sha256") if published else None,
        "contracts_missing": _missing_terms(root, manifest),
    }
