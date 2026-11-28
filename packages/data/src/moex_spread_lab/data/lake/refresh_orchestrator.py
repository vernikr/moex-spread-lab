"""Global 'Refresh all data' orchestrator: required set, resumable fetch, atomic apply."""

from __future__ import annotations

import json
import os
import shutil
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from moex_spread_lab.core.w0 import canonical_bytes, sha256_bytes
from moex_spread_lab.data import universe as _universe

from .inputs_manifest import load_contracts, read_inputs_manifest, write_inputs_manifest
from .io import atomic_write_json

REPORT_RELATIVE_PATH = "data/analytics/refresh-report.json"
STAGING_RELATIVE_PATH = "data/analytics/refresh-staging"
FAILURE_REASONS = frozenset({"retryable", "source_refused", "not_exists"})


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
    base_delay: float = 0.05
    rate_limit_sec: float = 0.0
    sleep_fn: Callable[[float], None] = time.sleep


SegmentFetcher = Callable[[dict[str, Any]], SegmentFetchResult]
ProgressCallback = Callable[[dict[str, Any]], None]


def is_offline_only() -> bool:
    return os.environ.get("MOEX_OFFLINE_ONLY") == "1"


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
    """Compute Class C required segments and Class A/B exclusions before downloading."""
    resolved = root.resolve()
    instruments = load_contracts(resolved)
    required: list[dict[str, Any]] = []
    excluded_nature: list[dict[str, Any]] = []
    excluded_no_data: list[dict[str, Any]] = []

    for pair in sorted(registry, key=lambda item: item["pair_id"]):
        pid, near, far = pair["pair_id"], pair["near"], pair["far"]
        win_from, win_till = _universe.HISTORY_WINDOWS.get(pid, ("", ""))
        expiry = cast(str | None, instruments.get(far, {}).get("expiry"))
        for tf in timeframes:
            seg: dict[str, Any] = {
                "id": f"{pid}|{tf}",
                "pair_id": pid,
                "near": near,
                "far": far,
                "timeframe": tf,
                "window_from": win_from,
                "window_till": win_till,
                "expiry": expiry,
            }
            if expiry and (as_of or win_from) and expiry < (as_of or win_from):
                excluded_nature.append({**seg, "reason": "expired_contract"})
            elif as_of and win_from and win_from > as_of:
                excluded_no_data.append({**seg, "reason": "future_period"})
            elif trading_days is not None and not any(
                win_from <= day <= win_till for day in trading_days
            ):
                excluded_no_data.append({**seg, "reason": "non_trading_days"})
            else:
                required.append(seg)
    return {
        "required": required,
        "excluded_nature": excluded_nature,
        "excluded_no_data": excluded_no_data,
    }


def _fetch_with_backoff(
    segment: dict[str, Any],
    fetcher: SegmentFetcher,
    options: RefreshOptions,
) -> SegmentFetchResult:
    attempt = 0
    while True:
        if options.rate_limit_sec > 0 and attempt > 0:
            options.sleep_fn(options.rate_limit_sec)
        result = fetcher(segment)
        if result.obtained or result.reason_code != "retryable" or attempt >= options.max_retries:
            return result
        options.sleep_fn(options.base_delay * (2**attempt))
        attempt += 1


def _staged_files_digest(staged_files: dict[str, bytes]) -> str:
    return sha256_bytes(
        canonical_bytes({rel: sha256_bytes(raw) for rel, raw in sorted(staged_files.items())})
    )


def _current_manifest_date(manifest: dict[str, Any] | None) -> str:
    if not manifest:
        return "—"
    summary = manifest.get("summary")
    if isinstance(summary, dict):
        till = cast(dict[str, Any], summary).get("h1_till")
        if isinstance(till, str) and till:
            return till
    gen = manifest.get("generated_at")
    return str(gen) if isinstance(gen, str) and gen else "—"


def _apply_staged_files(
    root: Path,
    staged_files: dict[str, bytes],
    options: RefreshOptions,
) -> tuple[bool, bool, str, str | None]:
    """Atomically apply staged files if content sha256 changed."""
    current_manifest = read_inputs_manifest(root)
    current_sha = cast(
        str | None, current_manifest.get("manifest_sha256") if current_manifest else None
    )
    current_date = _current_manifest_date(current_manifest)

    any_diff = any(
        not (root / rel).is_file() or (root / rel).read_bytes() != raw
        for rel, raw in staged_files.items()
    )
    if not any_diff and current_sha is not None:
        return False, True, f"Nothing to update. Data from {current_date}", current_sha

    for rel, raw in sorted(staged_files.items()):
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(f".{target.name}.tmp.{os.getpid()}")
        tmp.write_bytes(raw)
        os.replace(tmp, target)

    new_manifest = write_inputs_manifest(
        root,
        registry=options.registry,
        timeframes=options.timeframes,
        as_of=options.as_of,
    )
    new_sha = cast(str | None, new_manifest.get("manifest_sha256"))
    if current_sha is not None and new_sha == current_sha:
        return False, True, f"Nothing to update. Data from {current_date}", current_sha
    return True, False, "Applied", new_sha


def _load_completed_cache(cache_marker: Path) -> dict[str, list[str]]:
    if not cache_marker.is_file():
        return {}
    try:
        loaded: object = json.loads(cache_marker.read_text(encoding="utf-8"))
        return cast(dict[str, list[str]], loaded) if isinstance(loaded, dict) else {}
    except (OSError, ValueError):
        return {}


def _fetch_one_segment(
    seg: dict[str, Any],
    fetcher: SegmentFetcher | None,
    options: RefreshOptions,
    staging_dir: Path,
    completed_cache: dict[str, list[str]],
    staged_files: dict[str, bytes],
) -> dict[str, Any]:
    seg_id = str(seg["id"])
    if seg_id in completed_cache:
        for rel in completed_cache[seg_id]:
            cached_file = staging_dir / rel
            if cached_file.is_file():
                staged_files[rel] = cached_file.read_bytes()
        return {"id": seg_id, "obtained": True, "reason_code": "ok", "resumed": True}
    if fetcher is None:
        return {"id": seg_id, "obtained": False, "reason_code": "source_refused"}
    res = _fetch_with_backoff(seg, fetcher, options)
    if not res.obtained:
        code = res.reason_code if res.reason_code in FAILURE_REASONS else "source_refused"
        return {"id": seg_id, "obtained": False, "reason_code": code}
    rel_list: list[str] = []
    for rel, raw in (res.payload_files or {}).items():
        staged_files[rel] = raw
        out = staging_dir / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(raw)
        rel_list.append(rel)
    completed_cache[seg_id] = rel_list
    atomic_write_json(staging_dir / "completed.json", completed_cache)
    return {"id": seg_id, "obtained": True, "reason_code": "ok"}


def run_refresh(
    root: Path,
    fetcher: SegmentFetcher | None = None,
    *,
    options: RefreshOptions = RefreshOptions(),
    on_progress: ProgressCallback | None = None,
    check_cancelled: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Run global resumable refresh; apply atomically only when 100% of required segments succeed."""
    resolved = root.resolve()
    if is_offline_only():
        report: dict[str, Any] = {
            "status": "offline_disabled",
            "applied": False,
            "unchanged": False,
            "message": "Offline mode enabled (MOEX_OFFLINE_ONLY=1); refresh is disabled.",
            "segments": [],
            "excluded_nature": [],
            "excluded_no_data": [],
        }
        atomic_write_json(report_path(resolved), report)
        return report

    if on_progress:
        on_progress({"stage": "checking", "percent": 5, "label": "Проверка обязательного набора…"})
    plan = required_inputs(
        resolved,
        registry=options.registry,
        timeframes=options.timeframes,
        as_of=options.as_of,
        trading_days=options.trading_days,
    )
    required = plan["required"]
    staging_dir = resolved / STAGING_RELATIVE_PATH
    staging_dir.mkdir(parents=True, exist_ok=True)
    completed_cache = _load_completed_cache(staging_dir / "completed.json")
    staged_files: dict[str, bytes] = {}
    segment_reports: list[dict[str, Any]] = []
    total = len(required)

    for idx, seg in enumerate(required, start=1):
        if check_cancelled:
            check_cancelled()
        if on_progress:
            on_progress(
                {
                    "stage": "downloading",
                    "percent": int(10 + 75 * idx / max(total, 1)),
                    "current": idx,
                    "total": total,
                    "label": f"Загрузка: {idx} из {total} ({seg['id']})",
                }
            )
        segment_reports.append(
            _fetch_one_segment(seg, fetcher, options, staging_dir, completed_cache, staged_files)
        )

    failed = [s for s in segment_reports if not s["obtained"]]
    if failed:
        report = {
            "status": "failed",
            "applied": False,
            "unchanged": False,
            "message": "Not applied. Nothing changed",
            "failed_count": len(failed),
            "total_required": total,
            "segments": segment_reports,
            "excluded_nature": plan["excluded_nature"],
            "excluded_no_data": plan["excluded_no_data"],
        }
        atomic_write_json(report_path(resolved), report)
        return report

    if on_progress:
        on_progress({"stage": "applying", "percent": 92, "label": "Применение набора данных…"})
    applied, unchanged, message, new_sha = _apply_staged_files(resolved, staged_files, options)
    shutil.rmtree(staging_dir, ignore_errors=True)
    report = {
        "status": "unchanged" if unchanged else "applied",
        "applied": applied,
        "unchanged": unchanged,
        "message": message,
        "manifest_sha256": new_sha,
        "staged_digest": _staged_files_digest(staged_files),
        "total_required": total,
        "segments": segment_reports,
        "excluded_nature": plan["excluded_nature"],
        "excluded_no_data": plan["excluded_no_data"],
    }
    atomic_write_json(report_path(resolved), report)
    if on_progress:
        on_progress({"stage": "done", "percent": 100, "label": message})
    return report
