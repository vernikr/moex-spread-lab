"""Workbench responsiveness caches stay exact (#485)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import moex_spread_lab.web.routes_dev as routes_dev
import moex_spread_lab.web.routes_proof as routes_proof
import moex_spread_lab.web.server as web_server
from moex_spread_lab.strategies.base import StrategyRegistry
from moex_spread_lab.strategies.pair_screener import ScreenerInputs


def test_registry_payload_is_built_once_per_registry_and_timeframe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    builds: list[str] = []
    original = routes_proof._build_registry_payload

    def counting(registry: Any, timeframe: str) -> dict[str, Any]:
        builds.append(timeframe)
        return original(registry, timeframe)

    monkeypatch.setattr(routes_proof, "_build_registry_payload", counting)
    monkeypatch.setattr(routes_proof, "_REGISTRY_PAYLOADS", {})
    daily = routes_proof.strategy_registry_payload(timeframe="1d")
    assert routes_proof.strategy_registry_payload(timeframe="1d") is daily
    hourly = routes_proof.strategy_registry_payload(timeframe="1h")
    assert routes_proof.strategy_registry_payload(timeframe="1h") is hourly
    assert builds == ["1d", "1h"]
    assert {e["id"]: e["timeframe_supported"] for e in hourly["strategies"]}[
        "funding_only"
    ] is False

    # A refreshed (new) registry object invalidates the cached payload.
    fresh = StrategyRegistry(routes_proof.get_strategy_registry().as_dict())
    monkeypatch.setattr(routes_proof, "get_strategy_registry", lambda: fresh)
    rebuilt = routes_proof.strategy_registry_payload(timeframe="1d")
    assert rebuilt is not daily
    assert rebuilt == daily
    assert builds == ["1d", "1h", "1d"]


def test_proof_search_history_is_parsed_once_and_external_edits_are_noticed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    history = tmp_path / "data/analytics/proof-searches.jsonl"
    history.parent.mkdir(parents=True)
    history.write_text('{"run_id":"old"}\n', encoding="utf-8")
    parses: list[Path] = []
    original = web_server.ScreenerStore._run_ids

    def counting(path: Path) -> set[str]:
        parses.append(path)
        return original(path)

    monkeypatch.setattr(web_server.ScreenerStore, "_run_ids", staticmethod(counting))
    store = web_server.ScreenerStore(ScreenerInputs(tmp_path))
    try:
        for run_id in ("a", "b", "old", "a", "c"):
            store.save_proof_search({"run_id": run_id})
        assert len(parses) == 1
        # Another writer appends a record: the size changes, so the index re-reads.
        with history.open("a", encoding="utf-8") as handle:
            handle.write('{"run_id":"external"}\n')
        store.save_proof_search({"run_id": "external"})
        assert len(parses) == 2
    finally:
        store.close()
    ids = [json.loads(line)["run_id"] for line in history.read_text().splitlines()]
    assert ids == ["old", "a", "b", "c", "external"]


def test_health_reuses_git_state_within_the_ttl(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[str, ...]] = []

    def fake_git(args: list[str], **_kwargs: Any) -> str:
        calls.append(tuple(args[1:]))
        return "abc123\n" if args[1] == "rev-parse" else ""

    clock = [100.0]
    monkeypatch.setattr(routes_dev, "_GIT_STATE", {})
    monkeypatch.setattr(subprocess, "check_output", fake_git)
    monkeypatch.setattr(routes_dev.time, "monotonic", lambda: clock[0])
    assert routes_dev._git_state(tmp_path) == ("abc123", "")
    clock[0] += routes_dev.HEALTH_GIT_TTL_S / 2
    assert routes_dev._git_state(tmp_path) == ("abc123", "")
    assert len(calls) == 2
    clock[0] += routes_dev.HEALTH_GIT_TTL_S
    routes_dev._git_state(tmp_path)
    assert len(calls) == 4


def test_health_payload_reports_cached_git_fields(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(routes_dev, "_git_state", lambda _root: ("deadbeef", " M file"))
    lock = SimpleNamespace(locked=lambda: False)
    store = SimpleNamespace(
        inputs=SimpleNamespace(root=tmp_path),
        proof_search_lock=lock,
        proof_profile_lock=lock,
        proof_windows_lock=lock,
        refresh_lock=lock,
        _proof=None,
    )
    payload = routes_dev.health(store, 8765)
    assert payload["git_head"] == "deadbeef"
    assert payload["git_dirty"] is True
