"""Proven equivalent-query views over original SAME-SECID ISS responses, never forged pages."""

from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path
from typing import Any, cast
from urllib.parse import parse_qs, urlsplit

from moex_spread_lab.core.w0 import sha256_bytes
from moex_spread_lab.data.iss.iss_http import fetch_history, history_url

from .bar_types import DataLakeError
from .contract_refresh import read_terms

HISTORY_ROOT = "data/w1/history"
VIEWS_PATH = "data/w1/history-views.json"
HISTORY_FOLDERS = ("spread-history-cache", "carry-history-cache", "carry-screen-history-cache")


def query_key(query: dict[str, Any]) -> str:
    return "|".join(str(query[k]) for k in ("folder", "secid", "from", "till"))


def history_directory(root: Path, folder: str) -> Path:
    generated = root / HISTORY_ROOT / folder
    return generated if generated.is_dir() else root / "data" / folder


def required_columns(target: dict[str, Any]) -> set[str]:
    fields = {"TRADEDATE", "SECID", "SETTLEPRICE", "VOLUME"}
    return fields | {"SWAPRATE"} if target["funding"] else fields


def _life(root: Path, target: dict[str, Any], source: dict[str, Any]) -> dict[str, Any] | None:
    if source["from"] <= target["from"] and source["till"] >= target["till"]:
        return None
    term = read_terms(root).get(target["secid"], {})
    evidence = term.get("source", {})
    first, last = term.get("first_trade"), term.get("expiry")
    if (
        term.get("source_vintage")
        not in {"exact_description", "exact_description_with_current_tick_fallback"}
        or not isinstance(first, str)
        or not isinstance(last, str)
        or evidence.get("url") != f"https://iss.moex.com/iss/securities/{target['secid']}.json"
        or not re.fullmatch(r"[0-9a-f]{64}", str(evidence.get("raw_response_sha256", "")))
    ):
        raise DataLakeError("equivalent history needs exact instrument lifetime evidence")
    date.fromisoformat(first)
    date.fromisoformat(last)
    if (
        first > last
        or source["from"] > max(target["from"], first)
        or source["till"] < min(target["till"], last)
    ):
        raise DataLakeError("source query does not cover required instrument lifetime")
    return {"first_trade": first, "expiry": last, "source": evidence}


def _read_source(
    root: Path, target: dict[str, Any], source: dict[str, Any]
) -> tuple[dict[str, Any], list[dict[str, str]], dict[str, bytes]]:
    if source["folder"] not in HISTORY_FOLDERS or source["secid"] != target["secid"]:
        raise DataLakeError("equivalent history must use the same instrument")
    if not required_columns(target) <= set(source["fields"]):
        raise DataLakeError("equivalent history lacks required fields")
    for field in ("from", "till"):
        date.fromisoformat(source[field])
    directory = history_directory(root, source["folder"])
    result = fetch_history(
        source["secid"],
        source["from"],
        source["till"],
        cache_dir=directory,
        fields=tuple(source["fields"]),
        cache_only=True,
        delay_seconds=0,
        error=DataLakeError,
    )
    pages: list[dict[str, str]] = []
    files: dict[str, bytes] = {}
    for page in result["page_cache"]:
        name = f"{source['secid']}-{source['from']}-{source['till']}-{page['start']}.json"
        raw = (directory / name).read_bytes()
        document = json.loads(raw)
        if not re.fullmatch(r"[0-9a-f]{64}", str(document.get("raw_response_sha256", ""))):
            raise DataLakeError("source raw-response identity missing")
        payload = document["payload"]["history"]
        if not required_columns(target) <= set(payload["columns"]):
            raise DataLakeError("source page lacks required fields")
        pages.append({"path": f"data/{source['folder']}/{name}", "sha256": sha256_bytes(raw)})
        files[f"{HISTORY_ROOT}/{source['folder']}/{name}"] = raw
    return result, pages, files


def validate_view(root: Path, view: dict[str, Any]) -> dict[str, Any]:
    target, source = view["target"], view["source"]
    if _life(root, target, source) != view["instrument_life"]:
        raise DataLakeError("equivalent history lifetime evidence changed")
    result, pages, _ = _read_source(root, target, source)
    if pages != view["pages"]:
        raise DataLakeError("equivalent history source checksum mismatch")
    rows = [r for r in result["rows"] if target["from"] <= r["TRADEDATE"] <= target["till"]]
    if not rows or any(r.get("SECID") != target["secid"] for r in result["rows"]):
        raise DataLakeError("invalid equivalent history rows")
    return {
        **result,
        "rows": rows,
        "row_count": len(rows),
        "from": target["from"],
        "till": target["till"],
        "equivalent_source": view,
    }


def _candidate(path: Path, folder: str, secid: str) -> dict[str, Any]:
    raw: object = json.loads(path.read_bytes())
    if not isinstance(raw, dict):
        raise DataLakeError("invalid source page")
    page = cast(dict[str, Any], raw)
    url = page.get("url")
    if not isinstance(url, str):
        raise DataLakeError("source page URL missing")
    q = parse_qs(urlsplit(url).query)
    source: dict[str, Any] = {
        "folder": folder,
        "secid": secid,
        "from": q["from"][0],
        "till": q["till"][0],
        "fields": q["history.columns"][0].split(","),
    }
    expected = history_url(secid, source["from"], source["till"], 0, tuple(source["fields"]))
    if page["url"] != expected or path.name != f"{secid}-{source['from']}-{source['till']}-0.json":
        raise DataLakeError("source query identity mismatch")
    return source


def find_equivalent_history(
    root: Path,
    target: dict[str, Any],
    rejections: list[dict[str, str]] | None = None,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, bytes]] | None:
    """Reuse the first verifiable superset history; record why other candidates failed."""
    for folder in HISTORY_FOLDERS:
        for path in sorted(history_directory(root, folder).glob(f"{target['secid']}-*-0.json")):
            try:
                source = _candidate(path, folder, target["secid"])
                life = _life(root, target, source)
                _, pages, files = _read_source(root, target, source)
                view = {"target": target, "source": source, "instrument_life": life, "pages": pages}
                return validate_view(root, view), view, files
            except (OSError, ValueError, KeyError, TypeError) as exc:
                if rejections is not None:
                    rejections.append(
                        {
                            "candidate": f"{folder}/{path.name}",
                            "reason": f"{type(exc).__name__}: {exc}",
                        }
                    )
    return None


def read_views(root: Path) -> list[dict[str, Any]]:
    path = root / VIEWS_PATH
    if not path.is_file():
        return []
    raw: object = json.loads(path.read_bytes())
    if not isinstance(raw, dict):
        raise DataLakeError("invalid equivalent history views")
    value = cast(dict[str, Any], raw)
    views = value.get("views")
    if value.get("schema_version") != "msl.history-views.v1" or not isinstance(views, list):
        raise DataLakeError("invalid equivalent history views")
    result = cast(list[dict[str, Any]], views)
    try:
        keys = [query_key(view["target"]) for view in result]
    except (KeyError, TypeError) as exc:
        raise DataLakeError("invalid equivalent history view target") from exc
    if len(keys) != len(set(keys)):
        raise DataLakeError("duplicate equivalent history view target")
    return result
