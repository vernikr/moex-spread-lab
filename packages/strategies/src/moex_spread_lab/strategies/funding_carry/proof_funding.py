"""Offline funding evidence for execution proof. Raw exchange pages are never patched.

Resolve on the perpetual's own session sequence *before* selecting a far contract or
filtering its volume. A retrospectively estimated payment is not an observed signal.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

from moex_spread_lab.core.history_support import (
    require_clipped_sample,
    require_supported_days,
    support_metadata,
    supported_day,
)
from moex_spread_lab.core.settings import EvaluationSplit
from moex_spread_lab.core.w0 import W0Error
from moex_spread_lab.data import universe as _catalog
from moex_spread_lab.data.lake.history_windows import published_windows

from ..pair_data import (
    history_source,
    mart_file_available,
)
from .funding_recheck import format_evidence_notes
from .timeline import (
    DSVD_NOTICE,
    FX_NEW_REGIME,
    FX_PERPETUALS,
    LAUNCH_PERPETUALS,
    MAX_GAP,
    NO_CLEARING,
    POLICY,
    FundingTimeline,
    Mark,
    finite_rate,
    has_settle,
    published_rates,
    read_supplement,
    supplement_path,
)

HISTORY_WINDOWS: dict[str, tuple[str, str]] = _catalog.HISTORY_WINDOWS
PAIRS: tuple[dict[str, str], ...] = _catalog.PAIRS


def _file_exists(root: Path, path: Path) -> bool:
    avail = mart_file_available(root, path)
    return avail if avail is not None else path.is_file()


def _default_history_source(inputs: Any, pair_id: str, secid: str) -> dict[str, Any]:
    return history_source(inputs.root, pair_id, secid)


class ProofFunding:
    """Request-local snapshot, shared across maturities of the same perpetual in the catalog."""

    def __init__(
        self,
        inputs: Any,
        *,
        history_fn: Callable[..., dict[str, Any]] | None = None,
    ) -> None:
        self.inputs = inputs
        self._history_fn = history_fn or _default_history_source
        self._sources: dict[tuple[Path, str, str, str], dict[str, Any]] = {}
        self._timelines: dict[tuple[Path, str, str, str], FundingTimeline] = {}
        self._sessions: dict[tuple[Path, str, str, str], frozenset[str]] = {}
        self._market_dates: set[str] | None = None
        self._windows: dict[str, tuple[str, str]] | None = None

    def window(self, pair_id: str) -> tuple[str, str]:
        """Funding-history query window published with the active generation (#459)."""
        if self._windows is None:
            self._windows = published_windows(self.inputs.root)
        return self._windows.get(pair_id) or HISTORY_WINDOWS[pair_id]

    def source(self, pair_id: str, secid: str) -> dict[str, Any]:
        first, last = self.window(pair_id)
        directory = self.inputs.history_cache(pair_id)
        key = (directory, secid, first, last)
        if key not in self._sources:
            self._sources[key] = self._history_fn(self.inputs, pair_id, secid)
        return self._sources[key]

    def session_days(self, pair: Mapping[str, str]) -> frozenset[str]:
        pid, near = pair["pair_id"], pair["near"]
        start, end = self.window(pid)
        key = (self.inputs.history_cache(pid), near, start, end)
        if key not in self._sessions:
            candles = self.inputs.bars(pid, near, columns=("begin",)).rows
            days = {row["begin"][:10] for row in candles if isinstance(row.get("begin"), str)}
            days.update(str(row["TRADEDATE"]) for row in self.source(pid, near)["rows"])
            self._sessions[key] = frozenset(day for day in days if start <= day <= end)
        return self._sessions[key]

    def coverage_days(
        self, pair: Mapping[str, str], strategy: str, *, apply_support: bool = True
    ) -> frozenset[str]:
        """Potential pair span, not the perpetual's lifetime or positive-turnover dates.

        Candle strategies and settlement-based carry have different input spans.
        Preserve every perpetual session inside the overlapping bounds, including
        interior sessions with missing far observations or zero turnover.
        """
        spans: list[tuple[str, str]] = []
        for secid in (pair["near"], pair["far"]):
            if strategy == "funding_only":
                days = {str(r["TRADEDATE"]) for r in self.source(pair["pair_id"], secid)["rows"]}
            else:
                rows = self.inputs.bars(pair["pair_id"], secid, columns=("begin",)).rows
                days = {r["begin"][:10] for r in rows if isinstance(r.get("begin"), str)}
            if not days:
                return frozenset()
            spans.append((min(days), max(days)))
        start, end = max(a for a, _ in spans), min(b for _, b in spans)
        return frozenset(
            d
            for d in self.session_days(pair)
            if start <= d <= end and (not apply_support or supported_day(pair["near"], d))
        )

    def timeline(self, pair: Mapping[str, str]) -> FundingTimeline:
        pid, near = pair["pair_id"], pair["near"]
        start, end = self.window(pid)
        key = (self.inputs.history_cache(pid), near, start, end)
        if key not in self._timelines:
            published = published_rates(near, self.source(pid, near)["rows"])
            days = self.session_days(pair)
            verified = {
                d: r
                for d, r in read_supplement(self.inputs.root, near).items()
                if start <= d <= end
            }
            book = FundingTimeline(near, published, days, verified)
            if book.check_spans:
                extra = {
                    d
                    for d in self.market_dates()
                    if d not in published
                    and any(left < d < right for left, right in book.check_spans)
                }
                if extra:
                    book = FundingTimeline(near, published, days, verified, extra)
            self._timelines[key] = book
        return self._timelines[key]

    def _settled_dates(self, key: tuple[Path, str, str, str], pid: str, secid: str) -> set[str]:
        try:
            source = self._sources.get(key) or self._history_fn(self.inputs, pid, secid)
            return {str(r["TRADEDATE"]) for r in source["rows"] if has_settle(r)}
        except (ValueError, OSError, TypeError, KeyError):
            return set()

    def market_dates(self) -> set[str]:
        """Every cleared session present in the local pair histories."""
        if self._market_dates is None:
            dates: set[str] = set()
            seen: set[tuple[Path, str, str, str]] = set()
            for p in PAIRS:
                pid = p["pair_id"]
                a, b = self.window(pid)
                for secid in (p["near"], p["far"]):
                    directory = self.inputs.history_cache(pid)
                    key = (directory, secid, a, b)
                    if key in seen or not _file_exists(
                        self.inputs.root, directory / f"{secid}-{a}-{b}-0.json"
                    ):
                        continue
                    seen.add(key)
                    dates |= self._settled_dates(key, pid, secid)
            self._market_dates = dates
        return self._market_dates

    def _verify_strategy_funding(
        self,
        pair: Mapping[str, str],
        strategy: str,
        through: str | None,
    ) -> None:
        cutoff = through[:10] if through is not None else None
        book = self.timeline(pair)
        days = self.coverage_days(pair, strategy)
        if cutoff is not None:
            require_supported_days(pair["near"], [cutoff])
        if not days:
            require_supported_days(
                pair["near"], self.coverage_days(pair, strategy, apply_support=False)
            )
        if cutoff is None:
            require_clipped_sample(
                support_metadata(
                    pair["near"], self.coverage_days(pair, strategy, apply_support=False)
                ),
                len(days),
            )
        needed = book.require(days, through=cutoff)
        if not needed:
            raise W0Error("Нет расчётных дат в выбранном периоде.")
        if strategy == "funding_only":
            needed_settles = {d for d, m in needed.items() if m.kind != "no_clearing"}
            if absent := sorted(needed_settles - self.settlement_days(pair)):
                raise W0Error(
                    f"Нет расчётной цены одной из ног за {absent[0]}. Среднее заменяет только ставку, не цену."
                )

    def _verify_perpetual_funding(
        self,
        pair: Mapping[str, str],
        funding_files: Sequence[Path],
        reasons: dict[str, str],
        through: str | None = None,
    ) -> None:
        for name in ("mean_reversion", "funding_only"):
            if name in reasons:
                continue
            try:
                if not _file_exists(self.inputs.root, funding_files[0]):
                    raise W0Error("Нет локальных данных SWAPRATE.")
                self._verify_strategy_funding(pair, name, through)
            except (ValueError, OSError, KeyError, TypeError) as exc:
                reasons[name] = str(exc)

    def statuses(
        self,
        pair: Mapping[str, str],
        price_files: Sequence[Path],
        funding_files: Sequence[Path],
        *,
        through: str | None = None,
    ) -> tuple[dict[str, bool], dict[str, str]]:
        """Different signal inputs; funding permission never grants a missing settlement price."""
        is_perp = pair["family"] == "perpetual_quarterly_same_asset"
        reasons: dict[str, str] = {}
        for name, files in (("mean_reversion", price_files), ("funding_only", funding_files)):
            if name == "funding_only" and not is_perp:
                reasons[name] = "Стратегия фондирования требует вечного фьючерса."
            elif any(not _file_exists(self.inputs.root, p) for p in files):
                reasons[name] = "Нет локальных данных для выбранного интервала."
        if is_perp and len(reasons) < 2:
            self._verify_perpetual_funding(pair, funding_files, reasons, through)
        return {s: s not in reasons for s in ("mean_reversion", "funding_only")}, reasons

    def settlement_days(self, pair: Mapping[str, str]) -> set[str]:
        def _days(secid: str) -> set[str]:
            return {
                str(r["TRADEDATE"])
                for r in self.source(pair["pair_id"], secid)["rows"]
                if has_settle(r)
            }

        return (_days(pair["near"]) & _days(pair["far"])) - self.timeline(pair).no_clearing_dates

    def carry_window(self, pair: Mapping[str, str], share: float) -> FundingWindow:
        book = self.timeline(pair)
        coverage = self.coverage_days(pair, "funding_only")
        if not coverage:
            require_supported_days(
                pair["near"], self.coverage_days(pair, "funding_only", apply_support=False)
            )
        omitted = {d for d in coverage if d in book.marks and book.marks[d].kind == "no_clearing"}
        metadata = support_metadata(
            pair["near"],
            self.coverage_days(pair, "funding_only", apply_support=False),
        )
        return FundingWindow(
            book,
            coverage - omitted,
            share,
            omitted=omitted,
            settlement_days=self.settlement_days(pair),
            support=metadata,
        )


class FundingWindow:
    """A fixed set of payment sessions; full and prefix cuts use the same evidence."""

    def __init__(
        self,
        book: FundingTimeline,
        days: Iterable[str],
        validation_percent: float = 0,
        *,
        omitted: Iterable[str] = (),
        settlement_days: Iterable[str] | None = None,
        support: dict[str, Any] | None = None,
    ) -> None:
        require_supported_days(book.secid, days := tuple(days))
        self.support = support or {}
        require_clipped_sample(self.support, len(days))
        self.settlement_days = None if settlement_days is None else frozenset(settlement_days)
        self.book = book
        self.days = tuple(sorted(days))
        self.omitted = tuple(sorted(omitted))
        self.validation_percent = validation_percent
        self.training_end = (
            EvaluationSplit.from_dates(self.days, validation_percent).training[-1]
            if validation_percent
            else None
        )
        self.resolve = cache(self._resolve)

    def _resolve(
        self, through: str | None = None, start: str | None = None, end: str | None = None
    ) -> FundingEvidence:
        """Evidence for the sessions in `[start, end]` (a liquid window), or the whole history.

        A liquid window needs rates only from its first session on: earlier sessions are
        warmup for signals and hold no position. Its training end is split inside the window.
        """
        if through is not None:
            require_supported_days(self.book.secid, [through])
        bounded = start is not None or end is not None
        days = [
            day
            for day in self.days
            if (start is None or day >= start) and (end is None or day <= end)
        ]
        if not days:
            raise W0Error("Нет дат фондирования в выбранном периоде.")
        training_end = (
            EvaluationSplit.from_dates(days, self.validation_percent).training[-1]
            if bounded and self.validation_percent
            else self.training_end
        )
        marks = self.book.require(days, through=through, training_end=training_end)
        if not marks:
            raise W0Error("Нет расчётных дат в выбранном периоде.")
        if self.settlement_days is not None:
            required = {d for d, m in marks.items() if m.kind != "no_clearing"}
            if absent := sorted(required - self.settlement_days):
                raise W0Error(f"Нет расчётной цены одной из ног за {absent[0]}.")
        detail = self.book.provenance(marks)
        if self.support:
            detail["history_support"] = self.support
        omitted = [d for d in self.omitted if through is None or d <= through]
        if omitted:
            detail = {
                **detail,
                "funding_policy": POLICY,
                "funding_no_clearing_dates": omitted,
            }
        return FundingEvidence(
            marks, {d: m.value for d, m in marks.items() if m.value is not None}, detail
        )


@dataclass(slots=True)
class FundingEvidence:
    marks: dict[str, Mark]
    rates: dict[str, float]
    provenance: dict[str, Any]

    def notes(self) -> list[str]:
        return format_evidence_notes(self.provenance)


__all__ = [
    "DSVD_NOTICE",
    "FX_NEW_REGIME",
    "FX_PERPETUALS",
    "LAUNCH_PERPETUALS",
    "MAX_GAP",
    "NO_CLEARING",
    "POLICY",
    "FundingEvidence",
    "FundingTimeline",
    "FundingWindow",
    "Mark",
    "ProofFunding",
    "finite_rate",
    "has_settle",
    "published_rates",
    "read_supplement",
    "supplement_path",
]
