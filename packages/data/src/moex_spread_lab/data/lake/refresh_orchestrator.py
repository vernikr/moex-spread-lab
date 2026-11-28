"""Global explicit refresh: required historical windows, verified staging, all-or-nothing apply."""

from __future__ import annotations

import json
import os
import shutil
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, cast

from moex_spread_lab.core.w0 import canonical_bytes, sha256_bytes
from moex_spread_lab.data import universe as _universe

from .bar_types import DataLakeError, SealedH1Reader
from .inputs_manifest import load_contracts, pair_window
from .io import atomic_write_json, writer_lock
from .legacy_series import read_legacy_series
from .refresh_publication import publish_inputs

REPORT_RELATIVE_PATH = "data/analytics/refresh-report.json"
STAGING_RELATIVE_PATH = "data/analytics/refresh-staging"
FAILURE_REASONS = frozenset(
    {
        "retryable",
        "source_refused",
        "not_exists",
        "empty_response",
        "tls_error",
        "invalid_data",
        "seal_active",
        "invalid_window",
    }
)


@dataclass(frozen=True)
class SegmentFetchResult:
    obtained: bool
    reason_code: str = "ok"
    payload_files: dict[str, bytes] | None = None


@dataclass(frozen=True)
class RefreshOptions:
    registry: Sequence[dict[str, str]] = _universe.PAIRS
    timeframes: Sequence[str] = ("1d", "1h")
    as_of: str | None = None
    trading_days: set[str] | None = None
    max_retries: int = 2
    base_delay: float = 0.25
    rate_limit_sec: float = 0.1
    sleep_fn: Callable[[float], None] = time.sleep


SegmentFetcher = Callable[[dict[str, Any]], SegmentFetchResult]
ProgressCallback = Callable[[dict[str, Any]], None]


def is_offline_only() -> bool:
    return os.environ.get("MOEX_OFFLINE_ONLY") == "1"


def refresh_restriction(root: Path) -> str | None:
    try:
        return "seal_active" if SealedH1Reader(root).payload() is not None else None
    except DataLakeError:
        return "seal_mismatch"


def report_path(root: Path) -> Path:
    return root.resolve() / REPORT_RELATIVE_PATH


def read_last_refresh_report(root: Path) -> dict[str, Any] | None:
    try:
        raw: object = json.loads(report_path(root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return cast(dict[str, Any], raw) if isinstance(raw, dict) else None


def required_inputs(
    root: Path,
    *,
    registry: Sequence[dict[str, str]] = _universe.PAIRS,
    timeframes: Sequence[str] = ("1d", "1h"),
    as_of: str | None = None,
    trading_days: set[str] | None = None,
) -> dict[str, list[dict[str, Any]]]:
    instruments = load_contracts(root.resolve())
    plan: dict[str, list[dict[str, Any]]] = {
        "required": [],
        "excluded_nature": [],
        "excluded_no_data": [],
    }
    for pair in sorted(registry, key=lambda item: item["pair_id"]):
        start, end, expiry = pair_window(pair, instruments, as_of)
        for tf in timeframes:
            seg = {
                **pair,
                "id": f"{pair['pair_id']}|{tf}",
                "timeframe": tf,
                "window_from": start,
                "window_till": end,
                "expiry": expiry,
            }
            if start and end and start > end:
                reason = (
                    "future_period"
                    if start > (as_of or date.today().isoformat())
                    else "outside_instrument_life"
                )
                plan["excluded_nature"].append({**seg, "reason": reason})
            elif trading_days is not None and not any(start <= day <= end for day in trading_days):
                plan["excluded_no_data"].append({**seg, "reason": "non_trading_days"})
            else:
                plan["required"].append(seg)
    return plan


def _fetch_with_backoff(
    segment: dict[str, Any], fetcher: SegmentFetcher, options: RefreshOptions
) -> SegmentFetchResult:
    for attempt in range(options.max_retries + 1):
        if options.rate_limit_sec:
            options.sleep_fn(options.rate_limit_sec)
        result = fetcher(segment)
        if result.obtained or result.reason_code != "retryable" or attempt == options.max_retries:
            return result
        options.sleep_fn(options.base_delay * 2**attempt)
    raise RuntimeError("invalid refresh retry count")


def _allowed_paths(seg: dict[str, Any]) -> set[str]:
    return {
        f"data/w1/{folder}/{seg[leg]}_{seg['timeframe']}.json"
        for leg in ("near", "far")
        for folder in ("candles", "candles-screen", "candles/1h")
    }


def _validate_files(seg: dict[str, Any], files: dict[str, bytes], staging: Path) -> None:
    if not files or not set(files) <= _allowed_paths(seg):
        raise DataLakeError("invalid staged file membership")
    seen: dict[str, set[str]] = {}
    for rel, raw in files.items():
        target = staging / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)
        series = read_legacy_series(target)
        if (
            series.timeframe != seg["timeframe"]
            or series.interval != (60 if seg["timeframe"] == "1h" else 24)
            or series.secid not in (seg["near"], seg["far"])
            or target.name != f"{series.secid}_{series.timeframe}.json"
        ):
            raise DataLakeError("invalid staged series identity")
        seen[series.secid] = {
            row["begin"]
            for row in series.bars
            if seg["window_from"] <= row["begin"][:10] <= seg["window_till"]
        }
    common = seen.get(seg["near"], set()) & seen.get(seg["far"], set())
    if len(common) < 2:
        raise DataLakeError("incomplete pair coverage")


def _resume(seg: dict[str, Any], staging: Path, cache: dict[str, Any]) -> dict[str, bytes] | None:
    value = cache.get(seg["id"])
    if not isinstance(value, dict):
        return None
    records = cast(dict[str, str], value)
    if not records or not set(records) <= _allowed_paths(seg):
        return None
    try:
        files = {rel: (staging / rel).read_bytes() for rel in records}
        if any(sha256_bytes(raw) != records[rel] for rel, raw in files.items()):
            return None
        _validate_files(seg, files, staging)
        return files
    except (OSError, ValueError):
        return None


def _fetch_segment(
    seg: dict[str, Any],
    fetcher: SegmentFetcher,
    options: RefreshOptions,
    staging: Path,
    cache: dict[str, Any],
    staged: dict[str, bytes],
) -> dict[str, Any]:
    files = _resume(seg, staging, cache)
    resumed = files is not None
    if files is None:
        result = _fetch_with_backoff(seg, fetcher, options)
        if not result.obtained:
            code = result.reason_code if result.reason_code in FAILURE_REASONS else "invalid_data"
            return {"id": seg["id"], "obtained": False, "reason_code": code}
        files = result.payload_files or {}
        try:
            _validate_files(seg, files, staging)
        except (ValueError, OSError):
            return {"id": seg["id"], "obtained": False, "reason_code": "invalid_data"}
        cache[seg["id"]] = {rel: sha256_bytes(raw) for rel, raw in files.items()}
        atomic_write_json(staging / "completed.json", cache)
    staged.update(files)
    return {"id": seg["id"], "obtained": True, "reason_code": "ok", "resumed": resumed}


def _prepare_staging(root: Path, plan: dict[str, Any]) -> tuple[Path, dict[str, Any]]:
    baseline = {
        p.relative_to(root).as_posix(): sha256_bytes(p.read_bytes())
        for p in (root / "data/w1").rglob("*.json")
    }
    scope = sha256_bytes(
        canonical_bytes(
            {"version": 2, "plan": plan, "baseline": baseline, "date": date.today().isoformat()}
        )
    )
    staging = root / STAGING_RELATIVE_PATH / scope
    staging.mkdir(parents=True, exist_ok=True)
    try:
        cache = json.loads((staging / "completed.json").read_text())
    except (OSError, ValueError):
        cache = {}
    return staging, cast(dict[str, Any], cache) if isinstance(cache, dict) else {}


def _save_report(root: Path, report: dict[str, Any]) -> dict[str, Any]:
    previous = read_last_refresh_report(root) or {}
    report["checked_at"] = datetime.now(UTC).isoformat(timespec="seconds")
    report["last_successful_check"] = (
        report["checked_at"]
        if report["status"] in {"applied", "unchanged"}
        else previous.get("last_successful_check")
    )
    atomic_write_json(report_path(root), report)
    return report


def _run(
    root: Path,
    fetcher: SegmentFetcher,
    options: RefreshOptions,
    progress: ProgressCallback | None,
    cancelled: Callable[[], None] | None,
) -> dict[str, Any]:
    if progress:
        progress({"stage": "checking", "percent": 5, "label": "Проверка обязательного набора…"})
    plan = required_inputs(
        root,
        registry=options.registry,
        timeframes=options.timeframes,
        as_of=options.as_of,
        trading_days=options.trading_days,
    )
    staging, cache = _prepare_staging(root, plan)
    staged: dict[str, bytes] = {}
    reports: list[dict[str, Any]] = []
    total = len(plan["required"])
    for idx, seg in enumerate(plan["required"], start=1):
        if cancelled:
            cancelled()
        if progress:
            progress(
                {
                    "stage": "downloading",
                    "percent": int(10 + 75 * (idx - 1) / max(total, 1)),
                    "current": idx,
                    "total": total,
                    "label": f"Проверка и загрузка: {idx} из {total} ({seg['id']})",
                }
            )
        reports.append(_fetch_segment(seg, fetcher, options, staging, cache, staged))
    if cancelled:
        cancelled()
    failed = [s for s in reports if not s["obtained"]]
    report: dict[str, Any] = {
        "segments": reports,
        "excluded_nature": plan["excluded_nature"],
        "excluded_no_data": plan["excluded_no_data"],
        "total_required": total,
    }
    if failed:
        return _save_report(
            root,
            {
                **report,
                "status": "failed",
                "applied": False,
                "unchanged": False,
                "failed_count": len(failed),
                "message": "Не удалось получить все обязательные данные. Сохранённые данные не изменены",
            },
        )
    if progress:
        progress(
            {"stage": "applying", "percent": 92, "label": "Проверка и применение полного набора…"}
        )
    manifest_options = {
        "registry": options.registry,
        "timeframes": options.timeframes,
        "as_of": options.as_of,
        "trading_days": options.trading_days,
    }
    try:
        applied, unchanged, message, digest = publish_inputs(
            root, staged, manifest_options, cancelled
        )
    except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
        raise
    except (OSError, ValueError) as exc:
        return _save_report(
            root,
            {
                **report,
                "status": "failed",
                "applied": False,
                "unchanged": False,
                "reason_code": "seal_active" if str(exc) == "seal_active" else "publication_failed",
                "message": "Не удалось применить полный набор. Сохранённые данные не изменены",
            },
        )
    shutil.rmtree(root / STAGING_RELATIVE_PATH, ignore_errors=True)
    return _save_report(
        root,
        {
            **report,
            "status": "unchanged" if unchanged else "applied",
            "applied": applied,
            "unchanged": unchanged,
            "message": message,
            "manifest_sha256": digest,
        },
    )


def run_refresh(
    root: Path,
    fetcher: SegmentFetcher,
    *,
    options: RefreshOptions = RefreshOptions(),
    on_progress: ProgressCallback | None = None,
    check_cancelled: Callable[[], None] | None = None,
) -> dict[str, Any]:
    if not callable(fetcher):
        raise TypeError("Refresh provider is not configured")
    resolved = root.resolve()
    if is_offline_only():
        return _save_report(
            resolved,
            {
                "status": "offline_disabled",
                "applied": False,
                "unchanged": False,
                "message": "Обновление отключено: офлайн-режим",
                "segments": [],
                "excluded_nature": [],
                "excluded_no_data": [],
            },
        )
    with writer_lock(resolved / "data/analytics/refresh.lock"):
        restriction = refresh_restriction(resolved)
        if restriction:
            return _save_report(
                resolved,
                {
                    "status": "blocked",
                    "applied": False,
                    "unchanged": False,
                    "reason_code": restriction,
                    "message": "Обновление недоступно: защищённый часовой архив требует подготовки. Сохранённые данные доступны",
                    "segments": [],
                    "excluded_nature": [],
                    "excluded_no_data": [],
                },
            )
        return _run(resolved, fetcher, options, on_progress, check_cancelled)
