"""Retired pre-screens do not gate search; data and account integrity still apply."""

import json
import math
from pathlib import Path
from unittest.mock import patch

import pytest

from moex_spread_lab.core.settings import (
    ResearchSettings,
    read_settings,
    save_settings,
    settings_path,
)
from moex_spread_lab.core.w0 import W0Error
from moex_spread_lab.proof.proof_batch import checked_plateau
from moex_spread_lab.proof.proof_search import _tune, research_run
from moex_spread_lab.proof.service import ProofService
from proof_fixtures import screen_failures
from test_proof_batch import ACTIVE, C, P


def _assert_selected_book(
    result: dict,
    share: float,
    svc: ProofService,
    req: dict,
) -> None:
    assert result["status"] == "maximum_found"
    assert result["trial_count"] == ResearchSettings().optuna_trials
    assert result["group"]["member_count"] == 2
    assert result["group"]["result_mean_pp"] is not None
    assert (
        checked_plateau(svc, {**req, "parameters": result["selected_parameters"]})["plateau"]
        == result["plateau"]
    )
    for member in result["group"]["members"]:
        _assert_member_lamps(member, share, svc)
    assert svc.proof(ACTIVE)["selection"]["pair"] == ACTIVE["pair"]


def _assert_member_lamps(
    member: dict,
    share: float,
    svc: ProofService,
) -> None:
    evaluation = member["evaluation"]
    assert "failed_screens" not in evaluation
    assert not {"allow_failed_volume", "allow_failed_capital"}.intersection(evaluation)
    assert evaluation["validation_percent"] == share
    rerun = research_run(svc, member["selection"], optimize=False)
    assert rerun["evaluation"] == evaluation
    assert rerun["run_id"] == member["run_id"]
    assert not {"tradable_every_day", "passes_capital_screen"}.intersection(rerun["window"])


def test_migration_partial_writes_and_last_snapshot(tmp_path: Path):
    root = tmp_path
    path = settings_path(root)
    path.parent.mkdir(parents=True)
    legacy = '{"validation_percent": 17.5}\n'
    path.write_text(legacy)
    assert read_settings(root) == {
        "validation_percent": 17.5,
        "slippage_ticks": 1.0,
        "initial_capital_rub": 30000.0,
        "timeframe": "1d",
        "liquidity_period": "full",
        "liquidity_timeframe": "global",
        "price_fill": "reference_same_bar",
        "random_seed": 0,
        "margin_method": "constant_10pct_larger_leg",
        "optuna_trials": 80,
        "optuna_startup_trials": 10,
        "search_parameter_bounds": {},
        "search_start_parameters": {},
        "entry_volume_cap_percent": 5.0,
    }
    assert path.read_text() == legacy
    save_settings(root, {"slippage_ticks": 2.0})
    save_settings(root, {"validation_percent": 31.5})
    latest = save_settings(root, {"random_seed": 41})
    assert latest == {
        "validation_percent": 31.5,
        "slippage_ticks": 2.0,
        "initial_capital_rub": 30000.0,
        "timeframe": "1d",
        "liquidity_period": "full",
        "liquidity_timeframe": "global",
        "price_fill": "reference_same_bar",
        "random_seed": 41,
        "margin_method": "constant_10pct_larger_leg",
        "optuna_trials": 80,
        "optuna_startup_trials": 10,
        "search_parameter_bounds": {},
        "search_start_parameters": {},
        "entry_volume_cap_percent": 5.0,
    }


@pytest.mark.parametrize(
    "key",
    ["allow_failed_volume", "allow_failed_capital"],
    ids=["volume", "capital"],
)
@pytest.mark.parametrize(
    "bad",
    [None, "false", 1, 0, [], {}, True, False],
    ids=["none", "str", "one", "zero", "list", "dict", "true", "false"],
)
def test_retired_settings_rejected_without_partial_writes(tmp_path: Path, key, bad):
    root = tmp_path
    save_settings(root, {"slippage_ticks": 2.0})
    save_settings(root, {"validation_percent": 31.5})
    latest = save_settings(root, {"random_seed": 41})
    with pytest.raises(W0Error):
        save_settings(root, {key: bad, "validation_percent": 0})
    assert read_settings(root) == latest


@pytest.mark.parametrize(
    ("allow_volume", "allow_capital"),
    [(True, True), (False, True), (True, False), (False, False)],
    ids=["both-allowed", "volume-denied", "capital-denied", "both-denied"],
)
@pytest.mark.parametrize(
    ("thin_calendar", "share"),
    [(False, 0), (True, 25)],
    ids=["wide", "thin"],
)
def test_legacy_screen_settings_do_not_exclude_windows_from_search(
    tmp_path_factory: pytest.TempPathFactory,
    thin_calendar,
    share,
    allow_volume,
    allow_capital,
):
    root = tmp_path_factory.mktemp("screen-waivers")
    screen_failures(root, thin_calendar=thin_calendar)
    svc = ProofService(root)
    req = {**ACTIVE, "targets": [P, C]}
    path = settings_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    legacy = {
        "schema": "research-settings.v1",
        "validation_percent": share,
        "allow_failed_volume": allow_volume,
        "allow_failed_capital": allow_capital,
    }
    path.write_text(json.dumps(legacy))
    cfg = read_settings(root)
    assert not {"allow_failed_volume", "allow_failed_capital"}.intersection(cfg)
    preview = checked_plateau(svc, req)
    result = research_run(svc, req, optimize=True)
    assert preview["member_count"] == 2
    for key, value in cfg.items():
        if key not in {
            "optuna_trials",
            "search_start_parameters",
            "optuna_startup_trials",
            "search_parameter_bounds",
        }:
            assert preview[key] == value
    assert preview.get("excluded", []) == []
    assert result.get("excluded", []) == []
    _assert_selected_book(result, share, svc, req)


def test_mid_search_settings_change_only_affects_next_request(tmp_path_factory):
    root = tmp_path_factory.mktemp("mid-search")
    screen_failures(root)
    svc = ProofService(root)
    req = {**ACTIVE, "targets": [P, C]}

    def change_while_running(*args, **kwargs):
        save_settings(
            root,
            {
                "validation_percent": 50,
            },
        )
        return _tune(*args, **kwargs)

    with patch("moex_spread_lab.proof.proof_batch._tune", side_effect=change_while_running):
        r = research_run(svc, req, optimize=True)
    for e in [r["group"], *[m["evaluation"] for m in r["group"]["members"]]]:
        for k, v in ResearchSettings().metadata().items():
            assert e[k] == v
    assert r["group"]["result_mean_pp"] is not None
    next_ = research_run(svc, req, optimize=True)
    assert next_["status"] == "maximum_found"
    assert next_.get("excluded", []) == []
    assert next_["group"]["validation_percent"] == 50
    assert not {"allow_failed_volume", "allow_failed_capital"}.intersection(next_["group"])


def test_sizing_replaces_the_capital_screen_and_missing_data_still_excludes(tmp_path_factory):
    root = tmp_path_factory.mktemp("free-margin")
    screen_failures(root, thin_calendar=True)
    svc = ProofService(root)
    # A pair can no longer be priced out of a search: its margin is financed by taking
    # fewer contracts, never by excluding the target.
    req = {**ACTIVE, "parameters": {"lookback": 6, "entry_z": 0.8, "exit_z": 0.1}}
    r = research_run(svc, {**req, "targets": [P, C]}, optimize=True)
    assert r.get("excluded", []) == []
    cal = {
        **C,
        "strategy": "zscore_mean_reversion",
        "parameters": {"window": 10, "entry_z": 1.5, "exit_z": 0.5},
    }
    proof = research_run(svc, cal, optimize=False)
    assert len(proof["trades"]) > 0
    assert "passes_capital_screen" not in proof["window"]
    assert proof["sizing"]["mode"] == "max_affordable"
    assert all(trade["quantity"] >= 1 for trade in proof["trades"])
    r = proof["evaluation"]["result"]
    assert "reason" not in r
    assert isinstance(r["annualized_excess_pp"], float) and math.isfinite(r["annualized_excess_pp"])
    assert any(f["score"] is not None for f in proof["plateau"]["fields"].values())
    # Missing funding data isn't a volume exception. HTTP flags in a proof request are not an override.
    next((root / "data/carry-history-cache").glob("CNYRUBF-*.json")).unlink()
    r = research_run(svc, {**ACTIVE, "targets": [P, C]}, optimize=True)
    assert [x["target"] for x in r["excluded"]] == [P]
    assert "локальных данных" in r["excluded"][0]["reason"]
    assert r["trial_count"] == 0
    save_settings(root, {"slippage_ticks": 2.0})
    r = checked_plateau(svc, {**ACTIVE, "targets": [C], "allow_failed_volume": True})
    assert r["plateau"] is not None
    assert "allow_failed_volume" not in r


def _search_request() -> dict:
    """The funding search over the single pair target the two-screen fixture gates."""
    return {
        **P,
        "strategy": "funding_only",
        "parameters": {"lookback": 8},
        "targets": [P],
    }


def _volume_anomaly(tmp_path_factory, name: str) -> tuple[Path, ProofService]:
    """A thin-calendar root whose carry volume drops to 3 on one history row."""
    root = tmp_path_factory.mktemp(name)
    screen_failures(root, thin_calendar=True)
    svc = ProofService(root)
    path = next((root / "data/carry-history-cache").glob("CRZ6-*.json"))
    doc = json.loads(path.read_text())
    h = doc["payload"]["history"]
    v = h["columns"].index("VOLUME")
    h["data"][4][v] = 3
    path.write_text(json.dumps(doc))
    return root, svc


def test_two_failed_screens_on_one_carry_window_still_allow_the_search(tmp_path_factory):
    _root, svc = _volume_anomaly(tmp_path_factory, "two-failures")
    req = _search_request()
    r = research_run(svc, req, optimize=True)
    assert r["status"] == "maximum_found"
    assert "failed_screens" not in r["evaluation"]
    proof = research_run(svc, r["selection"], optimize=False)
    assert not {"tradable_every_day", "passes_capital_screen"}.intersection(proof["window"])


@pytest.mark.parametrize(
    ("volume", "capital"),
    [(False, True), (True, False), (False, False)],
    ids=["volume-denied", "capital-denied", "both-denied"],
)
def test_legacy_screen_flags_do_not_prevent_carry_search(tmp_path_factory, volume, capital):
    root, svc = _volume_anomaly(tmp_path_factory, "waive-both")
    req = _search_request()
    path = settings_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "validation_percent": 0,
                "allow_failed_volume": volume,
                "allow_failed_capital": capital,
            }
        )
    )
    r = research_run(svc, req, optimize=True)
    assert r["status"] == "maximum_found"
    assert r["trial_count"] == ResearchSettings().optuna_trials
    assert r.get("excluded", []) == []


def test_no_volume_observations_leave_the_plateau_unavailable(tmp_path_factory):
    root, svc = _volume_anomaly(tmp_path_factory, "no-observations")
    path = next((root / "data/carry-history-cache").glob("CRZ6-*.json"))
    doc = json.loads(path.read_text())
    h = doc["payload"]["history"]
    v = h["columns"].index("VOLUME")
    save_settings(root, ResearchSettings().metadata())
    for row in h["data"]:
        row[v] = None
    path.write_text(json.dumps(doc))
    r = checked_plateau(svc, _search_request())
    assert r["plateau"] is None
    assert "Нет наблюдений" in r["excluded"][0]["reason"]


def test_missing_reference_go_does_not_block_notional_method(tmp_path_factory):
    root = tmp_path_factory.mktemp("missing-margin")
    screen_failures(root, thin_calendar=True)
    svc = ProofService(root)
    # A missing reference margin is not a stress failure with known, financeable GO.
    path = root / "data/w1/current-intake.json"
    doc = json.loads(path.read_text())
    next(i for i in doc["instruments"] if i["secid"] == "SRZ6")["initial_margin"] = None
    path.write_text(json.dumps(doc))
    r = checked_plateau(svc, {**ACTIVE, "targets": [C]})
    assert r["plateau"] is not None
    assert not r.get("excluded")
