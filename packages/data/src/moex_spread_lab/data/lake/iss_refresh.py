"""Live ISS adapter for explicit global refresh, without writes to serving paths."""

from __future__ import annotations

import json
import ssl
import urllib.request
from collections.abc import Callable
from datetime import date
from functools import partial
from pathlib import Path
from typing import Any

import truststore

from moex_spread_lab.core.constants import (
    ISS_DELAY_S,
    ISS_TIMEOUT_S,
)
from moex_spread_lab.core.w0 import W0Error

from ..iss.candle_sessions import reconcile_daily_candles
from ..iss.catalog import normalize_iss_payload
from ..iss.contract_description import contract_record, description
from ..iss.iss_candles import fetch_candle_series
from ..iss.iss_http import IssIntakeError, cache_page_is_eligible, fetch_json_with_raw
from .bar_types import DataLakeError
from .candle_verification import prove_candle_file
from .contract_refresh import prepare_contracts
from .history_refresh import prepare_history
from .inputs_manifest import resolve_candle_source
from .legacy_series import read_legacy_series
from .refresh_orchestrator import (
    ProgressCallback,
    RefreshOptions,
    SegmentFetcher,
    SegmentFetchResult,
    is_offline_only,
    required_inputs,
)


def _bounds(plan: dict[str, Any]) -> dict[tuple[str, str], tuple[str, str]]:
    result: dict[tuple[str, str], tuple[str, str]] = {}
    for seg in plan["required"]:
        for leg in ("near", "far"):
            key = (seg[leg], seg["timeframe"])
            start, end = result.get(key, (seg["window_from"], seg["window_till"]))
            result[key] = min(start, seg["window_from"]), max(end, seg["window_till"])
    return result


def _load_existing(
    root: Path, secid: str, tf: str
) -> tuple[str, bytes | None, dict[str, Any] | None]:
    path = resolve_candle_source(root, secid, tf)
    rel = path.relative_to(root).as_posix() if path else f"data/w1/candles/{secid}_{tf}.json"
    if path is None:
        return rel, None, None
    try:
        series = read_legacy_series(path)
        if series.secid != secid or series.timeframe != tf:
            raise DataLakeError("invalid existing series identity")
        raw = path.read_bytes()
        return rel, raw, json.loads(raw)
    except (OSError, ValueError):
        return rel, None, None


def _covers(
    payload: dict[str, Any] | None, start: str, end: str, *, secid: str, timeframe: str
) -> bool:
    """Reuse only what the staging barrier will accept; anything else is refetched."""
    if not payload:
        return False
    try:
        proof = prove_candle_file(payload, secid=secid, timeframe=timeframe)
    except DataLakeError:
        return False
    if not proof.covers(start, end) or proof.sessions is False:
        return False
    return all(
        cache_page_is_eligible({"cached_at": receipt.get("received_at")}, end)
        for receipt in payload["candle_inventory"]["receipts"]
    )


def _merged_span(payload: dict[str, Any] | None, start: str, end: str) -> tuple[str, str]:
    """Receipts prove one exhausted source query, so a wider retained file is refetched whole."""
    if not payload:
        return start, end
    prior_from = str(payload.get("from") or "")
    prior_till = str(payload.get("till") or "")
    return (
        min(filter(None, (start, prior_from)), default=start),
        max(filter(None, (end, prior_till)), default=end),
    )


def _merge(
    existing: dict[str, Any] | None, fetched: dict[str, Any], start: str, end: str
) -> dict[str, Any]:
    old_rows = (
        {r["begin"]: r for r in existing["rows"] if not start <= r["begin"][:10] <= end}
        if existing
        else {}
    )
    old_rows.update({row["begin"]: row for row in fetched["rows"]})
    rows = [old_rows[k] for k in sorted(old_rows)]
    # Legacy files may carry an unread `source_availability` envelope; drop it on rewrite.
    base = {k: v for k, v in (existing or fetched).items() if k != "source_availability"}
    return {
        **base,
        "candle_inventory": fetched["candle_inventory"],
        "retrieval": fetched["retrieval"],
        "daily_sessions": fetched.get("daily_sessions"),
        "board": fetched["board"],
        "from": min(str(base.get("from") or start), start),
        "till": max(str(base.get("till") or end), end),
        "rows": rows,
        "row_count": len(rows),
        "coverage_status": "available",
    }


def _failure(exc: W0Error) -> str:
    text = str(exc).lower()
    code = text.split(":", 1)[0]
    if code in {"candle_history_unverified", "candle_retrieval_gap", "candle_source_inconsistent"}:
        return code
    if "certificate_verify_failed" in text or "certificate verify failed" in text:
        return "tls_error"
    if "404" in text:
        return "not_exists"
    if any(code in text for code in ("401", "403")):
        return "source_refused"
    if any(word in text for word in ("request failed", "429", "500", "502", "503", "504")):
        return "retryable"
    return "invalid_data"


_DEFAULT_OPTIONS = RefreshOptions()


class IssRefreshFetcher:
    def __init__(
        self,
        root: Path,
        options: RefreshOptions,
        opener: Callable[..., Any] | None,
        check_cancelled: Callable[[], None] | None,
    ):
        self.root = root.resolve()
        self.options = options
        self.opener = opener or partial(
            urllib.request.urlopen, context=truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        )
        self.check_cancelled = check_cancelled or (lambda: None)
        plan = required_inputs(
            self.root,
            registry=options.registry,
            timeframes=options.timeframes,
            as_of=options.as_of,
            trading_days=options.trading_days,
        )
        self.bounds = _bounds(plan)
        self.contract_catalog: list[dict[str, Any]] | None = None
        self.completed: dict[tuple[str, str], tuple[str, bytes]] = {}
        self.failed: dict[tuple[str, str], SegmentFetchResult] = {}
        self.last_failed_key: tuple[str, str] | None = None
        self.failure_detail: str | None = None

    def _open(self, request: urllib.request.Request | str, **kwargs: Any) -> Any:
        self.check_cancelled()
        if isinstance(request, str):
            request = urllib.request.Request(request)
        return self.opener(request, **kwargs)

    def _request(self, secid: str, tf: str, start: str, end: str) -> dict[str, Any] | str:
        if is_offline_only():
            return "source_refused"
        try:
            fetched = fetch_candle_series(
                secid=secid,
                interval=60 if tf == "1h" else 24,
                from_date=start,
                till_date=end,
                retries=0,
                timeout=ISS_TIMEOUT_S,
                delay_seconds=ISS_DELAY_S,
                opener=self._open,
            )
            if tf == "1d":
                fetched["daily_sessions"] = reconcile_daily_candles(
                    fetched, timeout=ISS_TIMEOUT_S, opener=self._open
                )
        except IssIntakeError as exc:
            self.failure_detail = str(exc)
            return _failure(exc)
        self.check_cancelled()
        return fetched if fetched["rows"] else "empty_response"

    def _fetch_leg(self, secid: str, tf: str, start: str, end: str) -> tuple[str, bytes] | str:
        self.check_cancelled()
        rel, original, payload = _load_existing(self.root, secid, tf)
        if original and _covers(payload, start, end, secid=secid, timeframe=tf):
            return rel, original
        if not start or not end or start > end:
            return "invalid_window"
        span_from, span_till = _merged_span(payload, start, end)
        fetched = self._request(secid, tf, span_from, span_till)
        if isinstance(fetched, str):
            return fetched
        merged = _merge(payload, fetched, span_from, span_till)
        return rel, (
            json.dumps(merged, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
        ).encode()

    def _contract_rows(self, suffix: str) -> list[dict[str, Any]]:
        url = f"https://iss.moex.com/iss/engines/futures/markets/forts/securities{suffix}.json"
        payload, received, digest, _ = fetch_json_with_raw(
            url, timeout=ISS_TIMEOUT_S, opener=self._open
        )
        normalized = normalize_iss_payload(
            payload, url=url, received_at=received, raw_sha256=digest
        )
        return [{**r, "source": normalized["source"]} for r in normalized["instruments"]]

    def _tick_donor(self, fields: dict[str, str]) -> dict[str, Any] | None:
        if self.contract_catalog is None:
            self.contract_catalog = self._contract_rows("")
        eligible = [
            r
            for r in self.contract_catalog
            if r["secid"] != fields["SECID"]
            and r.get("asset_code") == fields.get("ASSETCODE")
            and r.get("lot_size") == float(fields.get("LOTSIZE", "0"))
            and r.get("tick_size")
            and r.get("expiry", "") >= date.today().isoformat()
        ]
        return min(eligible, key=lambda r: (r["expiry"], r["secid"])) if eligible else None

    def _contract(self, secid: str) -> dict[str, Any] | str:
        if is_offline_only():
            return "source_refused"
        url = f"https://iss.moex.com/iss/securities/{secid}.json"
        try:
            payload, received, digest, _ = fetch_json_with_raw(
                url, timeout=ISS_TIMEOUT_S, opener=self._open
            )
            fields = description(payload, secid)
            try:
                rows = self._contract_rows(f"/{secid}")
            except IssIntakeError as exc:
                if "404" not in str(exc):
                    raise
                rows = []
            exact = next((r for r in rows if r["secid"] == secid), None)
            donor = self._tick_donor(fields) if not exact or not exact.get("tick_size") else None
            return contract_record(
                fields,
                exact,
                donor,
                {
                    "url": url,
                    "received_at": received,
                    "raw_response_sha256": digest,
                },
            )
        except IssIntakeError as exc:
            return (
                "contract_terms_missing" if "contract_terms_missing" in str(exc) else _failure(exc)
            )

    def prepare_contracts(
        self, staging: Path, segments: list[dict[str, Any]]
    ) -> tuple[dict[str, bytes], list[dict[str, Any]]]:
        self.check_cancelled()
        return prepare_contracts(
            self.root,
            staging,
            segments,
            self._contract,
            self.options.max_retries,
            self.options.sleep_fn,
            self.options.base_delay,
        )

    def prepare_history(
        self,
        staging: Path,
        segments: list[dict[str, Any]],
        progress: ProgressCallback | None = None,
    ) -> tuple[dict[str, bytes], list[dict[str, Any]]]:
        self.check_cancelled()
        return prepare_history(
            self.root, staging, segments, self._open, self.check_cancelled, _failure, progress
        )

    def retry_exhausted(self, result: SegmentFetchResult) -> None:
        if self.last_failed_key is not None:
            self.failed[self.last_failed_key] = result

    def __call__(self, seg: dict[str, Any]) -> SegmentFetchResult:
        self.failure_detail = None
        self.last_failed_key = None
        files: dict[str, bytes] = {}
        for leg in ("near", "far"):
            secid, tf = seg[leg], seg["timeframe"]
            key = (secid, tf)
            if key in self.failed:
                return self.failed[key]
            if key not in self.completed:
                start, end = self.bounds.get(key, (seg["window_from"], seg["window_till"]))
                result = self._fetch_leg(secid, tf, start, min(end, date.today().isoformat()))
                if isinstance(result, str):
                    self.last_failed_key = key
                    failure = SegmentFetchResult(False, result, detail=self.failure_detail)
                    if result != "retryable":
                        self.failed[key] = failure
                    return failure
                self.completed[key] = result
            rel, raw = self.completed[key]
            files[rel] = raw
        return SegmentFetchResult(True, payload_files=files)


def make_iss_fetcher(
    root: Path,
    *,
    options: RefreshOptions = _DEFAULT_OPTIONS,
    opener: Callable[..., Any] | None = None,
    check_cancelled: Callable[[], None] | None = None,
) -> SegmentFetcher:
    return IssRefreshFetcher(root, options, opener, check_cancelled)
