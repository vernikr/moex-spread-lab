"""Derived cache, opt-in cache telemetry and core JSON boundary contracts."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from moex_spread_lab.core.derived_cache import (
    HashedJSONCache,
    collect_cache_metrics,
    record_cache_lookup,
)
from moex_spread_lab.core.w0 import JSONBoundaryError, as_str_dict, load_object


class DomainError(ValueError):
    pass


def test_json_cache_hits_misses_and_context_cleanup():
    cache = HashedJSONCache(1)
    key = ("file", 1, 2)
    with collect_cache_metrics() as counters:
        assert cache.get(key) is None
        cache.put(key, ({"v": 1}, "hash"))
        assert cache.get(key) == ({"v": 1}, "hash")
        record_cache_lookup("zscore", True)
        assert counters == {"json_hits": 1, "json_misses": 1, "zscore_hits": 1, "zscore_misses": 0}
    cache.get(key)
    assert counters["json_hits"] == 1


def test_other_threads_do_not_contaminate_request():
    with collect_cache_metrics() as counters, ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(record_cache_lookup, "json", True).result()
        assert counters["json_hits"] == 0


def test_as_str_dict_narrows_json_object_and_keeps_nested_values() -> None:
    value = {"name": "demo", "values": [1, None, {"enabled": True}]}

    assert as_str_dict(value) == value


@pytest.mark.parametrize("value", [None, [], "text", {1: "not a JSON object"}])
def test_as_str_dict_rejects_non_object_or_non_string_keys(value: object) -> None:
    with pytest.raises(JSONBoundaryError, match="string keys"):
        as_str_dict(value, label="payload")


def test_load_object_reads_utf8_and_requires_object_root(tmp_path: Path) -> None:
    path = tmp_path / "data.json"
    path.write_text(json.dumps({"ключ": [1, "текст"]}, ensure_ascii=False), encoding="utf-8")

    assert load_object(path) == {"ключ": [1, "текст"]}

    path.write_text("[]", encoding="utf-8")
    with pytest.raises(JSONBoundaryError, match="JSON object"):
        load_object(path)


def test_load_object_preserves_the_callers_domain_exception(tmp_path: Path) -> None:
    path = tmp_path / "broken.json"
    path.write_text("{", encoding="utf-8")

    with pytest.raises(DomainError, match="cannot read settings"):
        load_object(path, label="settings", error=DomainError)


@pytest.mark.parametrize(
    "module",
    [
        "moex_spread_lab.core.cache_metrics",
        "moex_spread_lab.core.hashed_json_cache",
        "moex_spread_lab.core.json_types",
    ],
)
def test_retired_modules_cannot_be_imported(module: str) -> None:
    import importlib

    with pytest.raises(ModuleNotFoundError, match=module.replace(".", r"\.")) as exc:
        importlib.import_module(module)
    assert exc.value.name == module
