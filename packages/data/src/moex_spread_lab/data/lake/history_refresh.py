"""Required published funding history: explicit intake, isolated evidence, no rate estimates."""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any, cast

from moex_spread_lab.core.w0 import canonical_bytes, sha256_bytes
from moex_spread_lab.data import universe
from moex_spread_lab.data.iss.iss_http import (
    HISTORY_FIELDS,
    IssHistoryError,
    fetch_history,
    history_rows,
    history_url,
    is_safe_component,
    parse_history_total,
)

from .bar_types import DataLakeError

HISTORY_GENERATION = "data/w1/history"
HISTORY_REQUIREMENTS = "data/w1/history-requirements.json"


def required_history(segments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep exact consumer query windows; candle/lifetime clipping is not query identity."""
    queries: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    for seg in segments:
        if seg["near"] not in universe.PERPETUAL_HISTORY_STARTS:
            continue
        first, last = universe.HISTORY_WINDOWS[seg["pair_id"]]
        folder = universe.pair_history_folder(seg["pair_id"])
        for leg in ("near", "far"):
            key = folder, seg[leg], first, last
            queries[key] = {
                "folder": folder,
                "secid": seg[leg],
                "from": first,
                "till": last,
                "funding": leg == "near",
            }
    return [queries[key] for key in sorted(queries)]


def history_directory(root: Path, folder: str) -> Path:
    generated = root / HISTORY_GENERATION / folder
    return generated if generated.is_dir() else root / "data" / folder


def _prefix(query: dict[str, Any]) -> str:
    return f"{query['secid']}-{query['from']}-{query['till']}-"


def _read(directory: Path, query: dict[str, Any], **options: Any) -> dict[str, Any]:
    return fetch_history(
        query["secid"],
        query["from"],
        query["till"],
        cache_dir=directory,
        fields=HISTORY_FIELDS,
        allow_empty=True,
        **options,
    )


def _validate_rows(result: dict[str, Any], query: dict[str, Any]) -> None:
    """Validate identity, dates and column presence, never invent rows or replace nulls."""
    previous = ""
    for row in result["rows"]:
        day = row.get("TRADEDATE")
        if (
            row.get("SECID") != query["secid"]
            or not isinstance(day, str)
            or not query["from"] <= day <= query["till"]
            or day <= previous
            or "SETTLEPRICE" not in row
            or (query["funding"] and "SWAPRATE" not in row)
        ):
            raise DataLakeError("invalid required history row")
        previous = day
    if not result["rows"]:
        raise DataLakeError("empty required instrument history")


def _verified(directory: Path, query: dict[str, Any]) -> dict[str, Any]:
    result = _read(directory, query, delay_seconds=0, cache_only=True)
    _validate_rows(result, query)
    return result


def _query_files(
    directory: Path, query: dict[str, Any], result: dict[str, Any]
) -> dict[str, bytes]:
    return {
        f"{HISTORY_GENERATION}/{query['folder']}/{_prefix(query)}{page['start']}.json": (
            directory / f"{_prefix(query)}{page['start']}.json"
        ).read_bytes()
        for page in result["page_cache"]
    }


def _seed(root: Path, directory: Path, query: dict[str, Any]) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    source = history_directory(root, query["folder"])
    for page in source.glob(f"{_prefix(query)}*.json"):
        target = directory / page.name
        if not target.exists():
            shutil.copyfile(page, target)


def _discard_invalid_pages(directory: Path, query: dict[str, Any]) -> None:
    for path in directory.glob(f"{_prefix(query)}*.json"):
        try:
            start = int(path.stem.rsplit("-", 1)[-1])
            page = json.loads(path.read_bytes())
            if page["url"] != history_url(query["secid"], query["from"], query["till"], start):
                raise DataLakeError("wrong history query identity")
            payload = page["payload"]
            parse_history_total(payload, DataLakeError, start)
            rows = history_rows(payload.get("history"), "history", error=DataLakeError)
            if rows:
                _validate_rows({"rows": rows}, query)
        except (OSError, ValueError, KeyError, TypeError):
            path.unlink(missing_ok=True)


def _obtain(
    root: Path,
    directory: Path,
    query: dict[str, Any],
    opener: Callable[..., Any],
    cancelled: Callable[[], None],
) -> dict[str, Any]:
    _seed(root, directory, query)
    try:
        return _verified(directory, query)
    except (OSError, ValueError):
        pass
    cancelled()
    _discard_invalid_pages(directory, query)
    # Invalid source-count evidence must not keep an otherwise eligible bad page reusable.
    # First try missing-page intake; retain good pages across transport failures.
    try:
        result = _read(directory, query, opener=opener)
        _validate_rows(result, query)
        return result
    except IssHistoryError as exc:
        if any(word in str(exc).lower() for word in ("cursor", "неполная", "invalid", "columns")):
            for page in directory.glob(f"{_prefix(query)}*.json"):
                page.unlink()
        raise


def prepare_history(
    root: Path,
    staging: Path,
    segments: list[dict[str, Any]],
    opener: Callable[..., Any],
    cancelled: Callable[[], None],
    failure: Callable[[IssHistoryError], str],
    progress: Callable[[dict[str, Any]], None] | None = None,
) -> tuple[dict[str, bytes], list[dict[str, Any]]]:
    files: dict[str, bytes] = {}
    reports: list[dict[str, Any]] = []
    queries = required_history(segments)
    for index, query in enumerate(queries, start=1):
        cancelled()
        if progress:
            progress(
                {
                    "stage": "history",
                    "label": f"История фандинга: {index} из {len(queries)} ({query['secid']})",
                }
            )
        directory = staging / HISTORY_GENERATION / query["folder"]
        report: dict[str, Any] = {"id": f"history:{query['folder']}:{_prefix(query)}", **query}
        try:
            _validate_query(query)
            result = _obtain(root, directory, query, opener, cancelled)
            cancelled()
            files.update(_query_files(directory, query, result))
            reports.append(
                {
                    **report,
                    "obtained": True,
                    "reason_code": "ok",
                    "rows": result["row_count"],
                    "pages": len(result["page_cache"]),
                    "page_cache": result["page_cache"],
                    "validation_scope": "complete_source_response",
                    "published_zero_rows": sum(row.get("SWAPRATE") == 0 for row in result["rows"])
                    if query["funding"]
                    else None,
                    "missing_rate_rows": sum(row.get("SWAPRATE") is None for row in result["rows"])
                    if query["funding"]
                    else None,
                }
            )
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            raise
        except IssHistoryError as exc:
            reports.append({**report, "obtained": False, "reason_code": failure(exc)})
        except (OSError, ValueError, KeyError, TypeError):
            reports.append({**report, "obtained": False, "reason_code": "invalid_data"})
    if reports and all(report["obtained"] for report in reports):
        body = {
            "schema_version": "msl.history-requirements.v1",
            "queries": queries,
        }
        files[HISTORY_REQUIREMENTS] = canonical_bytes(body)
    return files, reports


def _validate_query(query: dict[str, Any]) -> None:
    if query.get("folder") not in {"carry-history-cache", "carry-screen-history-cache"}:
        raise DataLakeError("invalid required history folder")
    if not is_safe_component(query.get("secid")) or type(query.get("funding")) is not bool:
        raise DataLakeError("invalid required history identity")
    for field in ("from", "till"):
        value = query.get(field)
        if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
            raise DataLakeError("invalid required history date")
    if query["from"] > query["till"]:
        raise DataLakeError("invalid required history window")


def validate_required_history(root: Path, expected: list[dict[str, Any]] | None = None) -> None:
    """Recheck exact required queries in the candidate, before its mart can be activated."""
    path = root / HISTORY_REQUIREMENTS
    if not path.exists():
        if expected:
            raise DataLakeError("required history inventory missing")
        return  # Older offline-only generations predate explicit required-query intake.
    value: object = json.loads(path.read_bytes())
    if not isinstance(value, dict):
        raise DataLakeError("invalid history requirements")
    document = cast(dict[str, Any], value)
    if document.get("schema_version") != "msl.history-requirements.v1":
        raise DataLakeError("invalid history requirements")
    queries: object = document.get("queries")
    if not isinstance(queries, list) or (expected is not None and queries != expected):
        raise DataLakeError("required history inventory differs from refresh plan")
    for raw_query in cast(list[Any], queries):
        if not isinstance(raw_query, dict):
            raise DataLakeError("invalid required history query")
        query = cast(dict[str, Any], raw_query)
        _validate_query(query)
        _verified(root / HISTORY_GENERATION / query["folder"], query)


def history_requirements_digest(root: Path) -> str | None:
    path = root / HISTORY_REQUIREMENTS
    return sha256_bytes(path.read_bytes()) if path.exists() else None
