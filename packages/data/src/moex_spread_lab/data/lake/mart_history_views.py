"""Read equivalent-query views exclusively from a pinned verified mart generation."""

from __future__ import annotations

from typing import Any

from moex_spread_lab.data.iss.iss_http import HISTORY_PAGE_SIZE, history_url

from .bar_types import DataLakeError
from .history_reuse import required_columns
from .mart_reader import MartReader


def read_mart_history_view(
    reader: MartReader, view: dict[str, Any]
) -> tuple[list[dict[str, Any]], list[str]]:
    target, source = view["target"], view["source"]
    if source["secid"] != target["secid"]:
        raise DataLakeError("history view instrument mismatch")
    records = {r["page"]: r for r in reader.history_pages()}
    rows: list[dict[str, Any]] = []
    hashes: list[str] = []
    total: int | None = None
    for page, evidence in enumerate(view["pages"]):
        start = page * HISTORY_PAGE_SIZE
        record = records.get(evidence["path"], {})
        current = record.get("cursor_total")
        if (
            not record.get("eligible")
            or record.get("sha256") != evidence["sha256"]
            or type(current) is not int
            or current < 0
            or record.get("cursor_index") != start
            or record.get("url")
            != history_url(
                source["secid"], source["from"], source["till"], start, tuple(source["fields"])
            )
            or not required_columns(target) <= set(record.get("columns", []))
        ):
            raise DataLakeError("history view source page missing or invalid")
        if total is not None and total != current:
            raise DataLakeError("history view cursor total changed")
        total = current
        rows.extend(reader.history_rows(record["page"]))
        hashes.append(str(record.get("raw_response_sha256") or ""))
    if len(rows) != total:
        raise DataLakeError("history view source is incomplete")
    if any(r.get("SECID") != target["secid"] for r in rows):
        raise DataLakeError("history view row instrument mismatch")
    return [r for r in rows if target["from"] <= r["TRADEDATE"] <= target["till"]], hashes
