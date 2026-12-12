"""Persistent cache policy never reuses an unverified calculation snapshot."""

import importlib.metadata
import re
import tomllib
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from moex_spread_lab.core.settings import ResearchSettings, save_settings
from moex_spread_lab.core.w0 import W0Error
from moex_spread_lab.proof.cache import execution


@pytest.fixture
def snapshots(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    state: dict[str, Any] = {"epoch": "a" * 64, "code": "b" * 64, "registry": []}
    monkeypatch.delenv("MOEX_DERIVED_CACHE", raising=False)
    monkeypatch.setattr(
        execution, "require_mart", lambda root: SimpleNamespace(digest=state["epoch"])
    )
    monkeypatch.setattr(execution, "math_code_digest", lambda: state["code"])
    monkeypatch.setattr(execution, "get_strategy_registry", lambda: state["registry"])
    return state


def test_effective_settings_epochs_endpoints_and_environment_key_the_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, snapshots: dict[str, Any]
) -> None:
    calls: list[ResearchSettings] = []

    def run(settings: ResearchSettings) -> dict[str, Any]:
        calls.append(settings)
        return {"run_id": str(len(calls)), "capital": settings.initial_capital_rub}

    def get(endpoint: str = "run", selection: dict[str, Any] | None = None) -> dict[str, Any]:
        return execution.execute_cached(tmp_path, endpoint, selection or {}, run, lambda: None)

    first = get()
    assert get() == first and len(calls) == 1
    execution._cache.cache_clear()
    assert get() == first and len(calls) == 1
    get("windows")
    get(selection={"pair": "A/B"})
    save_settings(tmp_path, {"initial_capital_rub": 99999.0})
    assert get()["capital"] == 99999.0
    snapshots["epoch"] = "c" * 64
    get()
    snapshots["code"] = "d" * 64
    get()
    monkeypatch.setenv("MOEX_PROOF_REFERENCE_EVAL", "1")
    get()
    assert len(calls) == 7


def test_forged_builtin_module_name_cannot_enable_catalog_or_persistent_cache(
    tmp_path: Path, snapshots: dict[str, Any]
) -> None:
    from moex_spread_lab.core.contracts import plugin_is_builtin, plugin_trust_tier
    from moex_spread_lab.proof.strategy_catalog import get_proof_adapter_ids
    from moex_spread_lab.strategies.base import StrategyRegistry
    from moex_spread_lab.strategies.calendar_zscore.plugin import CalendarZscorePlugin

    class ForgedPlugin(CalendarZscorePlugin):
        __module__ = "moex_spread_lab.strategies.third_party_forged.plugin"
        strategy_id = "forged_cache_plugin"
        family_id = "forged_cache_plugin"
        proof_adapter = None
        trust_tier = "builtin"

    plugin = ForgedPlugin()
    registry = StrategyRegistry({plugin.strategy_id: plugin})
    snapshots["registry"] = [plugin]
    assert not plugin_is_builtin(plugin)
    assert plugin_trust_tier(plugin) == "plugin"
    assert plugin.strategy_id not in get_proof_adapter_ids(registry)

    execution.execute_cached(tmp_path, "windows", {}, lambda _: {"rows": []}, lambda: None)
    assert not (tmp_path / "data/analytics/proof-cache.sqlite").exists()


def test_bypass_external_plugins_and_unavailable_results(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, snapshots: dict[str, Any]
) -> None:
    calls: list[int] = []

    def run(_: ResearchSettings) -> dict[str, Any]:
        calls.append(1)
        return {"rows": [{"status": "unavailable"}]}

    monkeypatch.setenv("MOEX_DERIVED_CACHE", "0")
    execution.execute_cached(tmp_path, "windows", {}, run, lambda: None)
    assert not (tmp_path / "data/analytics/proof-cache.sqlite").exists()
    monkeypatch.delenv("MOEX_DERIVED_CACHE")
    snapshots["registry"] = [object()]
    monkeypatch.setattr(execution, "plugin_is_builtin", lambda plugin: False)
    execution.execute_cached(tmp_path, "windows", {}, run, lambda: None)
    assert not (tmp_path / "data/analytics/proof-cache.sqlite").exists()
    snapshots["registry"] = []
    execution.execute_cached(tmp_path, "windows", {}, run, lambda: None)
    execution.execute_cached(tmp_path, "windows", {}, run, lambda: None)
    assert len(calls) == 4


@pytest.mark.parametrize("change", ["epoch", "registry"])
def test_changed_snapshot_cannot_be_published(
    tmp_path: Path, snapshots: dict[str, Any], change: str
) -> None:
    def run(_: ResearchSettings) -> dict[str, Any]:
        snapshots[change] = "c" * 64 if change == "epoch" else []
        return {"run_id": "mixed"}

    with pytest.raises(W0Error, match="changed during proof calculation"):
        execution.execute_cached(tmp_path, "run", {}, run, lambda: None)
    snapshots["epoch"] = "a" * 64
    assert execution.execute_cached(
        tmp_path, "run", {}, lambda _: {"run_id": "fresh"}, lambda: None
    ) == {"run_id": "fresh"}


def test_cancellation_on_cache_hit_is_not_swallowed(
    tmp_path: Path, snapshots: dict[str, Any]
) -> None:
    def run(_: ResearchSettings) -> dict[str, Any]:
        return {"run_id": "cached"}

    execution.execute_cached(tmp_path, "run", {}, run, lambda: None)
    calls: list[int] = []

    def cancel() -> None:
        calls.append(1)
        raise ConnectionAbortedError("cancelled")

    with pytest.raises(ConnectionAbortedError, match="cancelled"):
        execution.execute_cached(tmp_path, "run", {}, run, cancel)
    assert len(calls) == 1


def test_environment_change_during_calculation_is_not_cached(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, snapshots: dict[str, Any]
) -> None:
    def run(_: ResearchSettings) -> dict[str, Any]:
        monkeypatch.setenv("MOEX_PROOF_REFERENCE_EVAL", "1")
        return {"run_id": "mixed"}

    monkeypatch.delenv("MOEX_PROOF_REFERENCE_EVAL", raising=False)
    with pytest.raises(W0Error, match="environment changed"):
        execution.execute_cached(tmp_path, "run", {}, run, lambda: None)
    monkeypatch.delenv("MOEX_PROOF_REFERENCE_EVAL", raising=False)
    assert execution.execute_cached(
        tmp_path, "run", {}, lambda _: {"run_id": "fresh"}, lambda: None
    ) == {"run_id": "fresh"}


def test_search_only_settings_keep_deterministic_cache_hits(
    tmp_path: Path, snapshots: dict[str, Any]
) -> None:
    calls: list[ResearchSettings] = []

    def run(settings: ResearchSettings) -> dict[str, Any]:
        calls.append(settings)
        return {"run_id": str(len(calls))}

    def get(endpoint: str) -> dict[str, Any]:
        return execution.execute_cached(tmp_path, endpoint, {}, run, lambda: None)

    endpoints = ("/api/proof/run", "/api/proof/plateau", "/api/proof/windows")
    first = {endpoint: get(endpoint) for endpoint in endpoints}
    for patch in (
        {"optuna_trials": 7},
        {"optuna_startup_trials": 0},
        {"search_parameter_bounds": {"mean_reversion": {"lookback": {"low": 10, "high": 25}}}},
        {"search_start_parameters": {"mean_reversion": {"lookback": 15}}},
    ):
        save_settings(tmp_path, patch)
        assert {endpoint: get(endpoint) for endpoint in endpoints} == first
    assert len(calls) == len(endpoints)
    save_settings(tmp_path, {"random_seed": 5})
    get("/api/proof/run")
    assert len(calls) == len(endpoints) + 1


def test_runtime_signature_records_compiled_fastcore_availability(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    execution.runtime_signature.cache_clear()
    monkeypatch.setattr(execution, "load_fastcore", lambda: None)
    assert execution.runtime_signature()["fastcore"] is False
    execution.runtime_signature.cache_clear()
    monkeypatch.setattr(execution, "load_fastcore", lambda: object())
    assert execution.runtime_signature()["fastcore"] is True
    execution.runtime_signature.cache_clear()


def _declared_distributions(pyproject: Path) -> tuple[set[str], set[str]]:
    with pyproject.open("rb") as handle:
        raw = tomllib.load(handle)["project"]["dependencies"]
    direct: set[str] = set()
    members: set[str] = set()
    for dep in raw:
        match = re.match(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)", dep)
        assert match is not None, dep
        name = re.sub(r"[-_.]+", "-", match.group(1)).lower()
        (members if name.startswith("msl-") else direct).add(name)
    return direct, members


def test_runtime_signature_probed_versions_have_declared_providers() -> None:
    """`pyarrow` is probed without import: msl-data must keep supplying the lake engine (#600)."""
    repo = Path(__file__).resolve().parents[3]
    direct, members = _declared_distributions(repo / "packages/proof/pyproject.toml")
    member_deps = {
        name
        for member in sorted(members)
        for name in _declared_distributions(
            repo / "packages" / member.removeprefix("msl-") / "pyproject.toml"
        )[0]
    }
    execution.runtime_signature.cache_clear()
    probed = execution.runtime_signature()["dependencies"]
    assert probed == {name: importlib.metadata.version(name) for name in ("pyarrow", "rustuna")}
    assert "rustuna" in direct
    assert "pyarrow" not in direct  # not imported by msl-proof; declaring it trips DEP002
    assert set(probed) <= direct | member_deps
    data_direct, _ = _declared_distributions(repo / "packages/data/pyproject.toml")
    assert "pyarrow" in data_direct
