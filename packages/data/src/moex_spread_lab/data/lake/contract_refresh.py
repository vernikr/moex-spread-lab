"""Exact contract terms for explicit refresh; never synthesize expired specifications."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from moex_spread_lab.core.w0 import validate_contract_terms

from .io import atomic_write_json

CURRENT = "data/w1/current-intake.json"
HISTORICAL = "data/w1/historical-contracts.json"


def read_terms(root: Path) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for rel in (HISTORICAL, CURRENT):
        path = root / rel
        if path.is_file():
            payload = json.loads(path.read_text())
            result.update({r["secid"]: r for r in payload.get("instruments", [])})
    return result


def required_secids(segments: list[dict[str, Any]]) -> list[str]:
    return sorted({seg[leg] for seg in segments for leg in ("near", "far")})


def validate_required_terms(root: Path, segments: list[dict[str, Any]]) -> None:
    terms = read_terms(root)
    for secid in required_secids(segments):
        validate_contract_terms(secid, terms.get(secid))


def _valid(secid: str, record: dict[str, Any] | None) -> bool:
    try:
        validate_contract_terms(secid, record)
        return True
    except ValueError:
        return False


def _document(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text()) if path.is_file() else {"instruments": []}


def _resolve(
    secid: str,
    staged: dict[str, dict[str, Any]],
    fetch: Callable[[str], dict[str, Any] | str],
    max_retries: int,
    sleep: Callable[[float], None],
    base_delay: float,
) -> dict[str, Any] | str:
    record = staged.get(secid)
    if _valid(secid, record):
        return record or {}
    for attempt in range(max_retries + 1):
        result = fetch(secid)
        if result != "retryable" or attempt == max_retries:
            return result
        sleep(base_delay * 2**attempt)
    raise RuntimeError("invalid retry count")


def _write_replacements(
    root: Path, staging: Path, replacements: dict[str, dict[str, Any]]
) -> dict[str, bytes]:
    payload = _document(root / HISTORICAL)
    historical = {r["secid"]: r for r in payload.get("instruments", [])}
    historical.update(replacements)
    atomic_write_json(staging / HISTORICAL, {**payload, "instruments": list(historical.values())})
    intake = _document(root / CURRENT)
    existing = {r["secid"]: r for r in intake.get("instruments", [])}
    for secid in existing.keys() & replacements.keys():
        existing[secid] = replacements[secid]
    atomic_write_json(staging / CURRENT, {**intake, "instruments": list(existing.values())})
    return {rel: (staging / rel).read_bytes() for rel in (CURRENT, HISTORICAL)}


def prepare_contracts(
    root: Path,
    staging: Path,
    segments: list[dict[str, Any]],
    fetch: Callable[[str], dict[str, Any] | str],
    max_retries: int,
    sleep: Callable[[float], None],
    base_delay: float,
) -> tuple[dict[str, bytes], list[dict[str, Any]]]:
    current = read_terms(root)
    try:
        staged = read_terms(staging)
    except (OSError, ValueError, KeyError, TypeError):
        staged = {}
    replacements: dict[str, dict[str, Any]] = {}
    reports: list[dict[str, Any]] = []
    for secid in required_secids(segments):
        if _valid(secid, current.get(secid)):
            continue
        record = _resolve(secid, staged, fetch, max_retries, sleep, base_delay)
        if isinstance(record, dict) and _valid(secid, record):
            replacements[secid] = record
        else:
            reports.append(
                {
                    "id": f"contract:{secid}",
                    "obtained": False,
                    "reason_code": record if isinstance(record, str) else "contract_terms_missing",
                }
            )
    files = _write_replacements(root, staging, replacements) if replacements else {}
    for secid in required_secids(segments):
        record = replacements.get(secid, current.get(secid, {}))
        tick = record.get("tick_size_source", {})
        if tick.get("basis") == "current_contract_fallback":
            reports.append(
                {
                    "id": f"contract:{secid}",
                    "obtained": True,
                    "reason_code": "current_contract_tick_fallback",
                    "donor_secid": tick["secid"],
                }
            )
    return files, reports
