"""Shared process-memoized ``MartReader`` views for ``strategies`` and ``proof``.

When ``data/mart`` is active under a workspace root, histories, contracts,
benchmark marks, and provenance digests are served directly from the verified
columnar mart without walking legacy JSON directories. When ``data/mart`` is
absent (synthetic legacy fixtures), helpers return ``None`` so callers retain
their JSON fallback.
"""

from __future__ import annotations

import hashlib
import math
import re
import threading
from collections import OrderedDict
from collections.abc import Callable, Generator
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from moex_spread_lab.core.margin import MARGIN_RATE
from moex_spread_lab.core.w0 import W0Error, validate_contract_terms
from moex_spread_lab.data.iss.iss_http import (
    HISTORY_FIELDS,
    HISTORY_PAGE_SIZE,
    HISTORY_SCHEMA,
    IssHistoryError,
    history_url,
)
from moex_spread_lab.data.lake.history_reuse import query_key
from moex_spread_lab.data.lake.io import dataset_lock
from moex_spread_lab.data.lake.mart_history_views import read_mart_history_view
from moex_spread_lab.data.lake.mart_manifest import MartSignature, mart_signature
from moex_spread_lab.data.lake.mart_reader import MartReader, acquire_mart_reader

_CURRENT_VINTAGES = frozenset({"current_snapshot", "fixture"})


@dataclass(frozen=True, slots=True)
class MartIndex:
    """O(1) in-memory indexes built once per verified ``MartReader`` generation."""

    reader: MartReader
    digest: str
    pages_by_dir: dict[str, dict[str, dict[str, Any]]]
    contracts_by_secid: dict[str, dict[str, Any]]
    current_contracts: tuple[dict[str, Any], ...]
    benchmark: tuple[list[str], dict[str, float]]
    benchmark_rows: dict[str, dict[str, Any]]


@dataclass(frozen=True, slots=True)
class _HistoryQuery:
    secid: str
    from_date: str
    till_date: str
    fields: tuple[str, ...]
    allow_empty: bool
    error: type[W0Error]


_MART_CACHE: OrderedDict[tuple[str, MartSignature], MartIndex] = OrderedDict()
_MART_LOCK = threading.Lock()


def _build_index(reader: MartReader) -> MartIndex:
    pages_by_dir: dict[str, dict[str, dict[str, Any]]] = {}
    for record in reader.history_pages():
        rel = Path(str(record["page"]))
        pages_by_dir.setdefault(rel.parent.as_posix(), {})[rel.name] = record
    contracts = reader.contracts()
    by_secid = {str(row["secid"]): row for row in contracts}
    current = tuple(row for row in contracts if row.get("source_vintage") in _CURRENT_VINTAGES)
    b_rows = {str(row["date"]): row for row in reader.benchmark_rows()}
    return MartIndex(
        reader=reader,
        digest=reader.digest,
        pages_by_dir=pages_by_dir,
        contracts_by_secid=by_secid,
        current_contracts=current or tuple(contracts),
        benchmark=reader.benchmark_marks(),
        benchmark_rows=b_rows,
    )


def active_mart_index(root: Path) -> MartIndex | None:
    """Return verified ``MartIndex`` for ``root`` when ``data/mart`` is active."""
    resolved = root.resolve()
    mart_dir = resolved / "data/mart"
    if not resolved.is_dir():
        return None
    with dataset_lock(resolved):
        sig = mart_signature(mart_dir)
        if sig is None:
            return None
        key = (str(resolved), sig)
        with _MART_LOCK:
            cached = _MART_CACHE.get(key)
            if cached is not None:
                _MART_CACHE.move_to_end(key)
                return cached
        reader = acquire_mart_reader(resolved)
        if reader is None:
            return None
        index = _build_index(reader)
        with _MART_LOCK:
            _MART_CACHE[key] = index
            _MART_CACHE.move_to_end(key)
            while len(_MART_CACHE) > 8:
                _MART_CACHE.popitem(last=False)
        return index


def active_mart(root: Path) -> MartReader | None:
    index = active_mart_index(root)
    return index.reader if index is not None else None


def require_mart(root: Path) -> MartReader:
    """Reject proof requests when there is no verified mart generation."""
    mart = active_mart(root)
    if mart is None:
        raise W0Error("Data Mart отсутствует: выполните build-mart или обновите данные.")
    return mart


def _root_for_data_file(path: Path, expected_parent: str) -> Path | None:
    resolved = path.resolve()
    if (
        len(resolved.parts) >= 4
        and resolved.parent.name == expected_parent
        and resolved.parents[1].name == "data"
    ):
        return resolved.parents[2]
    return None


def mart_file_available(root: Path, path: Path) -> bool | None:
    index = active_mart_index(root)
    if index is None:
        return None
    try:
        rel = path.resolve().relative_to(index.reader.root)
    except ValueError:
        return False
    if index.reader.source_available(rel):
        return True
    if rel.name in index.pages_by_dir.get(rel.parent.as_posix(), {}):
        return True
    # A verified equivalent query has no relabelled raw page on disk. Recognize
    # only its exact logical entry point, then recheck the bound original pages
    # just as the history reader does. Never grant a neighbouring query or page.
    for view in index.reader.manifest.get("history_views", []):
        target = view["target"]
        entry = (
            Path("data")
            / target["folder"]
            / (f"{target['secid']}-{target['from']}-{target['till']}-0.json")
        )
        if rel == entry:
            read_mart_history_view(index.reader, view)
            return True
    return False


def mart_cached_till_date(
    root: Path, history_from: str, cache_rel: str = "data/spread-history-cache"
) -> tuple[bool, str | None]:
    index = active_mart_index(root)
    if index is None:
        return False, None
    pattern = re.compile(rf"-{re.escape(history_from)}-(\d{{4}}-\d{{2}}-\d{{2}})-\d+\.json$")
    pages = index.pages_by_dir.get(cache_rel, {})
    dates = {m.group(1) for name in pages if (m := pattern.search(name))}
    return True, (max(dates) if dates else None)


def _read_verified_mart_page(
    index: MartIndex, pages: dict[str, dict[str, Any]], query: _HistoryQuery, start: int
) -> tuple[list[dict[str, Any]], str]:
    name = f"{query.secid}-{query.from_date}-{query.till_date}-{start}.json"
    record = pages.get(name)
    if record is None:
        raise query.error(
            f"ISS history page missing or unverified for {query.secid} at {start}; "
            "run online intake first"
        )
    expected_url = history_url(query.secid, query.from_date, query.till_date, start, query.fields)
    if not record.get("eligible") or record.get("url") != expected_url:
        raise query.error(
            f"ISS history page missing or unverified for {query.secid} at {start}; "
            "run online intake first"
        )
    total, cursor_index = record.get("cursor_total"), record.get("cursor_index")
    if (
        type(total) is not int
        or total < 0
        or type(cursor_index) is not int
        or cursor_index != start
    ):
        raise query.error("ISS history completeness evidence missing or invalid; rebuild Data Mart")
    return index.reader.history_rows(str(record["page"])), str(
        record.get("raw_response_sha256") or ""
    )


def _paginate_mart_history(
    index: MartIndex, pages: dict[str, dict[str, Any]], query: _HistoryQuery
) -> tuple[list[dict[str, Any]], list[str], int, list[dict[str, Any]]]:
    all_rows: list[dict[str, Any]] = []
    hashes: list[str] = []
    page_cache: list[dict[str, Any]] = []
    page = 0
    total: int | None = None
    while total is None or len(all_rows) < total:
        start = page * HISTORY_PAGE_SIZE
        block_rows, raw_hash = _read_verified_mart_page(index, pages, query, start)
        name = f"{query.secid}-{query.from_date}-{query.till_date}-{start}.json"
        current = pages[name]["cursor_total"]
        if total is not None and current != total:
            raise query.error("ISS history cursor total changed")
        total = current
        page_cache.append({"start": start, "source": "cache"})
        if not block_rows:
            if query.allow_empty and page == 0:
                hashes.append(raw_hash)
            break
        all_rows.extend(block_rows)
        hashes.append(raw_hash)
        page += 1
        if len(block_rows) < HISTORY_PAGE_SIZE:
            break
    if len(all_rows) != total:
        raise query.error(f"Incomplete ISS history: received {len(all_rows)} of {total}")
    return all_rows, hashes, page, page_cache


def mart_fetch_history(  # noqa: PLR0913 - mirrors fetch_history parameters
    root: Path,
    cache_dir: Path,
    secid: str,
    from_date: str,
    till_date: str,
    *,
    fields: tuple[str, ...] = HISTORY_FIELDS,
    allow_empty: bool = False,
    error: type[W0Error] = IssHistoryError,
) -> dict[str, Any] | None:
    index = active_mart_index(root)
    if index is None:
        return None
    return _fetch_index_history(
        index, cache_dir, _HistoryQuery(secid, from_date, till_date, fields, allow_empty, error)
    )


@contextmanager
def mart_history_batch(root: Path | None) -> Generator[Callable[..., Any]]:
    """Pin one verified generation under its shared publication lock for a bounded batch.

    No validation is cached across batches. Publication cannot replace the generation
    until the caller has finished reading all requested histories.
    """
    with dataset_lock(root.resolve()) if root is not None else nullcontext():
        index = active_mart_index(root) if root is not None else None
        owner, active = threading.get_ident(), True

        def read(
            cache_dir: Path,
            secid: str,
            from_date: str,
            till_date: str,
            *,
            fields: tuple[str, ...] = HISTORY_FIELDS,
        ) -> dict[str, Any] | None:
            if not active or threading.get_ident() != owner:
                raise RuntimeError("mart history batch must be read inside its owning context")
            if index is None:
                return None
            query = _HistoryQuery(secid, from_date, till_date, fields, False, IssHistoryError)
            return _fetch_index_history(index, cache_dir, query)

        try:
            yield read
        finally:
            active = False


def _fetch_index_history(
    index: MartIndex, cache_dir: Path, query: _HistoryQuery
) -> dict[str, Any] | None:
    try:
        cache_rel = cache_dir.resolve().relative_to(index.reader.root).as_posix()
    except ValueError:
        return None
    pages = index.pages_by_dir.get(cache_rel, {})
    target = {
        "folder": cache_rel.removeprefix("data/"),
        "secid": query.secid,
        "from": query.from_date,
        "till": query.till_date,
    }
    view = next(
        (
            v
            for v in index.reader.manifest.get("history_views", [])
            if query_key(v["target"]) == query_key(target)
        ),
        None,
    )
    if view is not None:
        try:
            all_rows, hashes = read_mart_history_view(index.reader, view)
        except ValueError as exc:
            raise query.error(str(exc)) from exc
        page_count = len(view["pages"])
        page_cache = [{"source": "equivalent_query", "page": p["path"]} for p in view["pages"]]
    else:
        all_rows, hashes, page_count, page_cache = _paginate_mart_history(index, pages, query)
    deduped = {str(row["TRADEDATE"]): row for row in all_rows if row.get("TRADEDATE")}
    rows = [deduped[key] for key in sorted(deduped)]
    if not rows and (not query.allow_empty or all_rows):
        raise query.error(f"empty EOD history for {query.secid}")
    return {
        "schema_version": HISTORY_SCHEMA,
        "secid": query.secid,
        "from": query.from_date,
        "till": query.till_date,
        "row_count": len(rows),
        "page_count": page_count,
        "page_cache": page_cache,
        "rows": rows,
        "source": {
            "endpoint": "MOEX ISS futures history",
            "raw_response_sha256": hashes,
            "rights_status": "accepted_project_assumption_personal_use",
            **({"equivalent_query": view} if view is not None else {}),
        },
    }


def _is_pos_num(val: Any) -> bool:
    return type(val) in (int, float) and math.isfinite(float(val)) and float(val) > 0


def mart_calendar_terms(root: Path, assets: tuple[str, ...]) -> dict[str, dict[str, Any]] | None:
    index = active_mart_index(root)
    if index is None:
        return None
    instruments = [
        row for row in index.current_contracts if row.get("expiry") and str(row["expiry"]) < "2100"
    ]
    result: dict[str, dict[str, Any]] = {}
    for asset in assets:
        live = sorted(
            (
                row
                for row in instruments
                if str(row["secid"]).startswith(asset) and len(str(row["secid"])) == len(asset) + 2
            ),
            key=lambda row: str(row["expiry"]),
        )
        if not live:
            continue
        first = live[0]
        if not (_is_pos_num(first.get("tick_value")) and _is_pos_num(first.get("tick_size"))):
            continue
        result[asset] = {
            "mult": float(first["tick_value"]) / float(first["tick_size"]),
            "tick_value": first["tick_value"],
            "tick_size": first["tick_size"],
            "margin_rate": MARGIN_RATE,
            "reference_contract": first["secid"],
        }
    return result


def mart_instruments(root: Path) -> dict[str, dict[str, Any]] | None:
    index = active_mart_index(root)
    return dict(index.contracts_by_secid) if index is not None else None


def mart_instruments_for_path(contracts_path: Path) -> dict[str, dict[str, Any]] | None:
    root = _root_for_data_file(contracts_path, "w1")
    return mart_instruments(root) if root is not None else None


def mart_pair_contracts(
    contracts_path: Path, near: str, far: str, *, error: type[W0Error] = W0Error
) -> tuple[dict[str, Any], str] | None:
    root = _root_for_data_file(contracts_path, "w1")
    if root is None:
        return None
    index = active_mart_index(root)
    if index is None:
        return None
    if near == far:
        raise error("near and far must be different contracts")
    selected: dict[str, Any] = {}
    for secid in (near, far):
        try:
            selected[secid] = dict(
                validate_contract_terms(secid, index.contracts_by_secid.get(secid))
            )
        except W0Error as exc:
            raise error(str(exc)) from exc
    contract_hashes = index.reader.manifest["contract_input_sha256"]
    cur_sha = str(contract_hashes["data/w1/current-intake.json"])
    hist_sha = contract_hashes.get("data/w1/historical-contracts.json")
    combined = (
        hashlib.sha256(f"{cur_sha}:{hist_sha}".encode("ascii")).hexdigest() if hist_sha else cur_sha
    )
    return selected, combined


def mart_benchmark_marks_for(benchmark_path: Path) -> tuple[list[str], dict[str, float]] | None:
    root = _root_for_data_file(benchmark_path, "benchmark")
    if root is None:
        return None
    index = active_mart_index(root)
    return index.benchmark if index is not None else None


def mart_benchmark_rows_for(
    benchmark_path: Path,
) -> tuple[dict[str, dict[str, Any]], str] | None:
    root = _root_for_data_file(benchmark_path, "benchmark")
    if root is None:
        return None
    index = active_mart_index(root)
    if index is None:
        return None
    return index.benchmark_rows, str(index.reader.manifest["benchmark_input_sha256"])


def mart_input_hashes(root: Path) -> dict[str, str | None] | None:
    index = active_mart_index(root)
    if index is None:
        return None
    contract_hashes = index.reader.manifest["contract_input_sha256"]
    return {
        "benchmark_sha256": str(index.reader.manifest["benchmark_input_sha256"]),
        "contracts_sha256": str(contract_hashes["data/w1/current-intake.json"]),
        "historical_contracts_sha256": contract_hashes.get("data/w1/historical-contracts.json"),
    }


def mart_history_file_digests(
    root: Path, cache_rel: str, names: dict[str, str | None]
) -> dict[str, str] | None:
    index = active_mart_index(root)
    if index is None:
        return None
    pages = index.pages_by_dir.get(cache_rel, {})
    provenance: dict[str, str] = {}
    for label, secid in names.items():
        if not secid:
            continue
        prefix = f"{secid}-"
        matches = sorted(name for name in pages if name.startswith(prefix))
        if matches:
            provenance[f"{label}_sha256"] = str(pages[matches[-1]]["sha256"])
    return provenance
