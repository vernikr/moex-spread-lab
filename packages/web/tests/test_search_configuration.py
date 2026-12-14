"""Search-only bounds preserve strategy/manual domains and constrain both search paths."""

import threading
from types import SimpleNamespace

import pytest

from moex_spread_lab.core.settings import ResearchSettings, read_settings
from moex_spread_lab.core.w0 import W0Error
from moex_spread_lab.proof.landscape import Axis, Landscape
from moex_spread_lab.proof.proof_kernel import TuningOptions, run_tuning
from moex_spread_lab.proof.search_configuration import validate_search_settings
from moex_spread_lab.web.dispatch import handle_post_settings


@pytest.mark.parametrize(
    "bounds",
    [
        {"lookback": {"low": 6.5, "high": 30}},
        {"lookback": {"low": 21, "high": 30}},
        {"lookback": {"low": 1, "high": 30}},
        {"lookback": {"low": 0, "high": 1}},
        {"entry_z": {"low": 0, "high": 2}},
        {"lookback": {"low": 10, "high": 9}},
        {"foreign": {"low": 1, "high": 2}},
    ],
)
def test_invalid_search_bounds_are_atomic(tmp_path, bounds):
    store = SimpleNamespace(
        inputs=SimpleNamespace(root=tmp_path), settings_and_search_history_lock=threading.Lock()
    )
    before = read_settings(tmp_path)
    with pytest.raises(W0Error):
        handle_post_settings(
            "/api/settings",
            {
                "optuna_trials": 4,
                "search_parameter_bounds": {"mean_reversion": bounds},
            },
            store,
        )
    assert read_settings(tmp_path) == before


@pytest.mark.parametrize("startup", [-1, 1.5, True, 10001])
def test_invalid_warmup(startup):
    with pytest.raises(W0Error):
        ResearchSettings(optuna_startup_trials=startup)


def test_warmup_and_bounds_persist_without_financial_metadata(tmp_path):
    store = SimpleNamespace(
        inputs=SimpleNamespace(root=tmp_path), settings_and_search_history_lock=threading.Lock()
    )
    data = {
        "optuna_startup_trials": 0,
        "search_parameter_bounds": {
            "mean_reversion": {"lookback": {"low": 10, "high": 25}},
        },
    }
    handle_post_settings("/api/settings", data, store)
    saved = ResearchSettings(**read_settings(tmp_path))
    validate_search_settings(saved)
    assert saved.optuna_startup_trials == 0
    assert saved.search_parameter_bounds == data["search_parameter_bounds"]
    assert saved.metadata() == ResearchSettings().metadata()


def test_signed_exit_and_expanding_window_search_settings_round_trip(tmp_path):
    store = SimpleNamespace(
        inputs=SimpleNamespace(root=tmp_path), settings_and_search_history_lock=threading.Lock()
    )
    data = {
        "search_start_parameters": {
            "mean_reversion": {"lookback": 0, "entry_z": 3.0, "exit_z": -2.0}
        },
        "search_parameter_bounds": {
            "mean_reversion": {
                "lookback": {"low": 0, "high": 5},
                "exit_z": {"low": -2.0, "high": 0.0},
            }
        },
    }
    handle_post_settings("/api/settings", data, store)
    saved = ResearchSettings(**read_settings(tmp_path))
    validate_search_settings(saved)
    assert (
        saved.search_start_parameters["mean_reversion"]
        == data["search_start_parameters"]["mean_reversion"]
    )
    assert saved.search_parameter_bounds == data["search_parameter_bounds"]


def test_search_bounds_restrict_trials_and_fixed_dimensions_without_changing_axis():
    axes = {
        "lookback": Axis(5, 80, 1, "int"),
        "entry_z": Axis(0.5, 5, 0.1),
        "exit_z": Axis(0, 4, 0.1),
    }
    seed = {"lookback": 20, "entry_z": 2.0, "exit_z": 0.5}
    bounds = {
        "lookback": {"low": 20, "high": 20},
        "entry_z": {"low": 0.5, "high": 2.5},
        "exit_z": {"low": 0.5, "high": 1.5},
    }
    seen = []

    def objective(p):
        seen.append(p)
        return {"utility": p["entry_z"]}

    run_tuning(
        Landscape(axes, objective), seed, axes, 100, TuningOptions(40, None, 3, None, 0, bounds)
    )
    assert seen and seen[0] == seed
    assert all(
        p["lookback"] == 20 and 0.5 <= p["exit_z"] <= 1.5 and p["exit_z"] < p["entry_z"] <= 2.5
        for p in seen
    )
    assert axes["lookback"].low == 5


def test_empty_training_intersection_is_not_silently_widened():
    axes = {"lookback": Axis(5, 80, 1, "int")}
    with pytest.raises(W0Error, match="обучающей"):
        run_tuning(
            Landscape(axes, lambda _: {"utility": 1}),
            {"lookback": 20},
            axes,
            10,
            TuningOptions(1, None, 3, None, 10, {"lookback": {"low": 20, "high": 30}}),
        )


@pytest.mark.parametrize("choose_strategy", [False, True])
def test_actual_search_paths_forward_warmup_and_bounds(tmp_path, choose_strategy):
    from unittest.mock import patch

    import rustuna

    from moex_spread_lab.proof.proof_search import research_run
    from moex_spread_lab.proof.service import ProofService
    from proof_fixtures import PAIR, fixture

    fixture(tmp_path)
    bounds = {"mean_reversion": {"lookback": {"low": 20, "high": 20}}}
    cfg = ResearchSettings(
        optuna_trials=3, optuna_startup_trials=0, random_seed=3, search_parameter_bounds=bounds
    )
    original = rustuna.samplers.TPESampler
    with patch.object(rustuna.samplers, "TPESampler", wraps=original) as sampler:
        service = ProofService(tmp_path)
        try:
            result = research_run(
                service,
                {**PAIR, "optimize_strategy": choose_strategy},
                optimize=True,
                settings_override=cfg,
            )
        finally:
            service.close()
    assert sampler.call_args_list
    assert all(
        call.kwargs["n_startup_trials"] == 0 and call.kwargs["multivariate"] is True
        for call in sampler.call_args_list
    )
    rows = [
        r for r in result["candidates"] if r.get("strategy", "mean_reversion") == "mean_reversion"
    ]
    assert rows and all(r["parameters"]["lookback"] == 20 for r in rows)
    metadata = result["strategy_search"] if choose_strategy else result["search_configuration"]
    assert metadata["search_parameter_bounds"] == bounds
    assert metadata["optuna_startup_trials"] == 0


def test_conflicting_partial_posts_cannot_publish_an_unvalidated_combination(tmp_path):
    store = SimpleNamespace(
        inputs=SimpleNamespace(root=tmp_path), settings_and_search_history_lock=threading.Lock()
    )
    bounds = {"search_parameter_bounds": {"mean_reversion": {"lookback": {"low": 10, "high": 25}}}}
    start = {"search_start_parameters": {"mean_reversion": {"lookback": 30}}}
    barrier = threading.Barrier(2)
    outcomes: list[str] = []

    def post(body):
        barrier.wait()
        try:
            handle_post_settings("/api/settings", body, store)
            outcomes.append("saved")
        except W0Error:
            outcomes.append("rejected")

    threads = [threading.Thread(target=post, args=(body,)) for body in (bounds, start)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(outcomes) == ["rejected", "saved"]
    validate_search_settings(ResearchSettings(**read_settings(tmp_path)))


def test_full_form_post_repairs_corrupt_settings_with_search_keys(tmp_path):
    from moex_spread_lab.core.settings import settings_path

    store = SimpleNamespace(
        inputs=SimpleNamespace(root=tmp_path), settings_and_search_history_lock=threading.Lock()
    )
    form = read_settings(tmp_path) | {
        "validation_percent": 10,
        "search_start_parameters": {"mean_reversion": {"lookback": 20}},
    }
    settings_path(tmp_path).parent.mkdir(parents=True)
    settings_path(tmp_path).write_text("{corrupt", encoding="utf-8")
    _, saved = handle_post_settings("/api/settings", form, store)
    assert saved == form == read_settings(tmp_path)


def test_partial_post_validates_the_whole_merged_snapshot(tmp_path):
    store = SimpleNamespace(
        inputs=SimpleNamespace(root=tmp_path), settings_and_search_history_lock=threading.Lock()
    )
    handle_post_settings(
        "/api/settings",
        {"search_parameter_bounds": {"mean_reversion": {"lookback": {"low": 10, "high": 25}}}},
        store,
    )
    before = read_settings(tmp_path)
    with pytest.raises(W0Error, match="начальная точка"):
        handle_post_settings(
            "/api/settings",
            {"search_start_parameters": {"mean_reversion": {"lookback": 30}}},
            store,
        )
    assert read_settings(tmp_path) == before
