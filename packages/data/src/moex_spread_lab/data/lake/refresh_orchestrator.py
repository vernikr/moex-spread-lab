"""Global explicit refresh: required historical windows, verified staging, all-or-nothing apply."""

from __future__ import annotations

import json
import os
import shutil
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Protocol, cast, runtime_checkable

from moex_spread_lab.core.constants import (
    ISS_BACKOFF_BASE_S,
    ISS_DELAY_S,
    REFRESH_DOWNLOAD_PCT_SPAN,
    REFRESH_DOWNLOAD_PCT_START,
    REFRESH_PCT_APPLYING,
    REFRESH_PCT_CONTRACTS,
    REFRESH_PCT_REQUIRED_READY,
    REFRESH_PCT_VALIDATING,
)
from moex_spread_lab.core.history_support import FX_SUPPORTED_FROM, support_range
from moex_spread_lab.core.w0 import canonical_bytes, sha256_bytes
from moex_spread_lab.data import universe as _universe

from .history_refresh import required_history
from .inputs_manifest import load_contracts, pair_window
from .io import atomic_write_json, writer_lock
from .mart_sources import FileDigests
from .refresh_progress import phase
from .refresh_publication import publish_inputs
from .refresh_staging import RefreshStaging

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
        "candle_retrieval_unverified",
        "candle_history_unverified",
        "candle_retrieval_gap",
        "candle_source_inconsistent",
        "contract_terms_missing",
        "invalid_window",
    }
)


@dataclass(frozen=True)
class SegmentFetchResult:
    obtained: bool
    reason_code: str = "ok"
    payload_files: dict[str, bytes] | None = None
    detail: str | None = None


@dataclass(frozen=True)
class RefreshOptions:
    registry: Sequence[dict[str, str]] = _universe.PAIRS
    timeframes: Sequence[str] = ("1d", "1h")
    as_of: str | None = None
    trading_days: set[str] | None = None
    max_retries: int = 2
    base_delay: float = ISS_BACKOFF_BASE_S
    rate_limit_sec: float = ISS_DELAY_S
    sleep_fn: Callable[[float], None] = time.sleep


ProgressCallback = Callable[[dict[str, Any]], None]


class SegmentFetcher(Protocol):
    """Callable required-data provider shared by live refresh and test providers."""

    def __call__(self, seg: dict[str, Any]) -> SegmentFetchResult: ...


@runtime_checkable
class SupportsRetryExhaustion(Protocol):
    """Optional hook for providers that deduplicate failures after orchestrator retries."""

    def retry_exhausted(self, result: SegmentFetchResult) -> None: ...


@runtime_checkable
class SupportsContractPreparation(Protocol):
    """Optional typed capability for contract terms needed by publication."""

    def prepare_contracts(
        self, staging: Path, segments: list[dict[str, Any]]
    ) -> tuple[dict[str, bytes], list[dict[str, Any]]]: ...


@runtime_checkable
class SupportsHistoryPreparation(Protocol):
    """Optional typed capability for required, receipt-backed history."""

    def prepare_history(
        self,
        staging: Path,
        segments: list[dict[str, Any]],
        progress: ProgressCallback | None = None,
    ) -> tuple[dict[str, bytes], list[dict[str, Any]]]: ...


@dataclass(frozen=True)
class ProviderCapabilities:
    """Explicit optional provider surface; call sites no longer probe with ``getattr``."""

    contracts: SupportsContractPreparation | None
    history: SupportsHistoryPreparation | None


def _provider_capabilities(provider: SegmentFetcher) -> ProviderCapabilities:
    contracts = provider if isinstance(provider, SupportsContractPreparation) else None
    history = provider if isinstance(provider, SupportsHistoryPreparation) else None
    return ProviderCapabilities(contracts=contracts, history=history)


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


def _support_exclusion(
    pair: dict[str, str], start: str | None, end: str | None
) -> list[dict[str, Any]]:
    support = support_range(pair["near"], start or "", end or "")
    if support and start and start < FX_SUPPORTED_FROM:
        return [{"id": pair["pair_id"], **support}]
    return []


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
        "excluded_history_support": [],
    }
    for pair in sorted(registry, key=lambda item: item["pair_id"]):
        start, end, expiry = pair_window(pair, instruments, as_of)
        plan["excluded_history_support"].extend(_support_exclusion(pair, start, end))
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
        if result.obtained or result.reason_code != "retryable":
            return result
        if attempt == options.max_retries:
            if isinstance(fetcher, SupportsRetryExhaustion):
                fetcher.retry_exhausted(result)
            return result
        options.sleep_fn(options.base_delay * 2**attempt)
    raise RuntimeError("invalid refresh retry count")


def _fetch_segment(
    seg: dict[str, Any],
    fetcher: SegmentFetcher,
    options: RefreshOptions,
    staging: RefreshStaging,
) -> dict[str, Any]:
    resumed = staging.available(seg)
    if not resumed:
        result = _fetch_with_backoff(seg, fetcher, options)
        if not result.obtained:
            code = result.reason_code if result.reason_code in FAILURE_REASONS else "invalid_data"
            return {
                "id": seg["id"],
                "obtained": False,
                "reason_code": code,
                **({"detail": result.detail} if result.detail else {}),
            }
        try:
            staging.store(seg, result.payload_files or {})
        except (ValueError, OSError):
            return {"id": seg["id"], "obtained": False, "reason_code": "invalid_data"}
    return {"id": seg["id"], "obtained": True, "reason_code": "ok", "resumed": resumed}


def _prepare_staging(
    root: Path, plan: dict[str, Any], digests: FileDigests
) -> tuple[Path, dict[str, Any]]:
    baseline = {
        p.relative_to(root).as_posix(): digests.sha256(p)
        for p in (root / "data/w1").rglob("*.json")
    }
    scope = sha256_bytes(
        canonical_bytes(
            {"version": 2, "plan": plan, "baseline": baseline, "date": date.today().isoformat()}
        )
    )
    staging = root / STAGING_RELATIVE_PATH / scope
    staging.mkdir(parents=True, exist_ok=True)
    _prune_staging(root / STAGING_RELATIVE_PATH, staging)
    try:
        cache = json.loads((staging / "completed.json").read_text())
    except (OSError, ValueError):
        cache = {}
    return staging, cast(dict[str, Any], cache) if isinstance(cache, dict) else {}


def _prune_staging(staging_root: Path, keep: Path) -> None:
    """A scope hash embeds the day, so staging directories of other days can never be resumed."""
    try:
        entries = list(staging_root.iterdir())
    except OSError:
        return
    for entry in entries:
        if entry.name != keep.name and entry.is_dir():
            shutil.rmtree(entry, ignore_errors=True)


def _finalize_report(root: Path, report: dict[str, Any]) -> dict[str, Any]:
    previous = read_last_refresh_report(root) or {}
    report["checked_at"] = datetime.now(UTC).isoformat(timespec="seconds")
    report["last_successful_check"] = (
        report["checked_at"]
        if report["status"] in {"applied", "unchanged"}
        else previous.get("last_successful_check")
    )
    return report


def _save_report(root: Path, report: dict[str, Any]) -> dict[str, Any]:
    final = _finalize_report(root, report)
    atomic_write_json(report_path(root), final)
    return final


def _collect_auxiliary(
    capabilities: ProviderCapabilities,
    plan: dict[str, Any],
    staging: Path,
    candle_failed: bool,
    progress: ProgressCallback | None,
) -> tuple[dict[str, bytes], list[dict[str, Any]]]:
    """Contract specifications and funding history are unusable once a required candle window failed."""
    files: dict[str, bytes] = {}
    reports: list[dict[str, Any]] = []
    if candle_failed:
        return files, reports
    contracts = capabilities.contracts
    if contracts is not None:
        if progress:
            progress(
                {
                    "stage": "contracts",
                    "percent": REFRESH_PCT_CONTRACTS,
                    "label": "Загрузка недостающих спецификаций контрактов…",
                }
            )
        try:
            contract_files, reports = contracts.prepare_contracts(staging, plan["required"])
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            raise
        except (OSError, ValueError, KeyError, TypeError):
            contract_files = {}
            reports = [{"id": "contract:all", "obtained": False, "reason_code": "invalid_data"}]
        files.update(contract_files)
    history = capabilities.history
    if history is not None:
        history_files, history_reports = history.prepare_history(
            staging, plan["required"], progress
        )
        files.update(history_files)
        reports.extend(history_reports)
    return files, reports


def _collect(  # noqa: PLR0913 - explicit capabilities make the pipeline boundary auditable
    root: Path,
    fetcher: SegmentFetcher,
    capabilities: ProviderCapabilities,
    options: RefreshOptions,
    plan: dict[str, Any],
    progress: ProgressCallback | None,
    cancelled: Callable[[], None] | None,
    digests: FileDigests,
) -> tuple[dict[str, bytes], list[dict[str, Any]]]:
    staging, cache = _prepare_staging(root, plan, digests)
    inputs = RefreshStaging(staging, cache)
    reports: list[dict[str, Any]] = []
    total = len(plan["required"])
    for idx, seg in enumerate(plan["required"], start=1):
        if cancelled:
            cancelled()
        if progress:
            progress(
                {
                    "stage": "downloading",
                    "percent": int(
                        REFRESH_DOWNLOAD_PCT_START
                        + REFRESH_DOWNLOAD_PCT_SPAN * (idx - 1) / max(total, 1)
                    ),
                    "current": idx,
                    "total": total,
                    "label": f"Сбор обязательного набора: {idx} из {total} ({seg['id']})",
                }
            )
        reports.append(_fetch_segment(seg, fetcher, options, inputs))
    if cancelled:
        cancelled()
    auxiliary_files, auxiliary_reports = _collect_auxiliary(
        capabilities, plan, staging, any(not item["obtained"] for item in reports), progress
    )
    staged: dict[str, bytes] = {}
    if all(item["obtained"] for item in [*reports, *auxiliary_reports]):
        if progress:
            progress(
                {
                    "stage": "validating",
                    "percent": REFRESH_PCT_VALIDATING,
                    "label": "Проверка полного набора перед применением…",
                }
            )
        with phase(
            progress,
            "staged_validation",
            REFRESH_PCT_VALIDATING,
            "Проверка собранных свечных окон…",
        ):
            staged = inputs.validate(plan["required"], reports, cancelled, progress)
    staged.update(auxiliary_files)
    reports.extend(auxiliary_reports)
    return staged, reports


def _candle_session_warnings(files: dict[str, bytes]) -> list[dict[str, Any]]:
    warnings: list[dict[str, Any]] = []
    for path, raw in sorted(files.items()):
        if not path.endswith("_1d.json"):
            continue
        payload = json.loads(raw)
        sessions = cast(dict[str, Any], payload.get("daily_sessions") or {})
        classification = cast(dict[str, Any], sessions.get("classification", {}))
        for field in ("candles_without_history", "unknown_trade_count_days"):
            if days := classification.get(field):
                warnings.append(
                    {
                        "id": payload["secid"],
                        "reason_code": "candle_history_calendar_difference",
                        "kind": field,
                        "dates": days,
                        "detail": ", ".join(days),
                    }
                )
    return warnings


def _run(
    root: Path,
    fetcher: SegmentFetcher,
    options: RefreshOptions,
    progress: ProgressCallback | None,
    cancelled: Callable[[], None] | None,
) -> dict[str, Any]:
    if progress:
        progress(
            {
                "stage": "checking",
                "percent": REFRESH_PCT_REQUIRED_READY,
                "label": "Проверка обязательного набора…",
            }
        )
    plan = required_inputs(
        root,
        registry=options.registry,
        timeframes=options.timeframes,
        as_of=options.as_of,
        trading_days=options.trading_days,
    )
    # One digest memo per refresh: the staging scope, reuse check and mart build hash
    # each unchanged file once instead of walking the tree three or four times (#466).
    digests = FileDigests()
    capabilities = _provider_capabilities(fetcher)
    staged, reports = _collect(
        root, fetcher, capabilities, options, plan, progress, cancelled, digests
    )
    total = len(plan["required"])
    failed = [s for s in reports if not s["obtained"]]
    report: dict[str, Any] = {
        "segments": reports,
        "candle_session_warnings": _candle_session_warnings(staged),
        "excluded_nature": plan["excluded_nature"],
        "excluded_no_data": plan["excluded_no_data"],
        "excluded_history_support": plan["excluded_history_support"],
        "total_required": total,
        "total_required_history": len(required_history(plan["required"]))
        if capabilities.history is not None
        else 0,
    }
    if failed:
        return _finalize_report(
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
            {
                "stage": "applying",
                "percent": REFRESH_PCT_APPLYING,
                "label": "Проверка и применение полного набора…",
            }
        )
    manifest_options = {
        "registry": options.registry,
        "timeframes": options.timeframes,
        "as_of": options.as_of,
        "trading_days": options.trading_days,
        "require_contracts": capabilities.contracts is not None,
        "contract_segments": plan["required"],
        "history_queries": required_history(plan["required"])
        if capabilities.history is not None
        else None,
    }
    try:
        applied, unchanged, message, digest = publish_inputs(
            root, staged, manifest_options, cancelled, progress, digests
        )
    except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
        raise
    except (OSError, ValueError):
        return _finalize_report(
            root,
            {
                **report,
                "status": "failed",
                "applied": False,
                "unchanged": False,
                "reason_code": "publication_failed",
                "message": "Не удалось применить полный набор. Сохранённые данные не изменены",
            },
        )
    shutil.rmtree(root / STAGING_RELATIVE_PATH, ignore_errors=True)
    return _finalize_report(
        root,
        {
            **report,
            "status": "unchanged" if unchanged else "applied",
            "applied": applied,
            "unchanged": unchanged,
            "message": message
            + (
                f". Валютные вечные фьючерсы: расчёт с {FX_SUPPORTED_FROM}; "
                "ранние периоды исключены из расчёта, исходная история сохранена"
                if plan["excluded_history_support"]
                else ""
            ),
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
        timings: dict[str, float] = {}

        def measured(event: dict[str, Any]) -> None:
            if "phase_seconds" in event:
                timings[event["stage"]] = event["phase_seconds"]
                return
            if on_progress:
                on_progress(event)

        # One explicit horizon per refresh (#459): plan, history queries and manifest
        # share it, even if the refresh crosses midnight.
        horizon = replace(options, as_of=options.as_of or date.today().isoformat())
        report = _run(resolved, fetcher, horizon, measured, check_cancelled)
        return _save_report(resolved, {**report, "phase_timings_seconds": timings})
