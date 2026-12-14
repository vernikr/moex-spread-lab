"""Regression contracts for the seeded Rustuna trial engine, the landscape
diagnostics it drives, and the bounded offline trial budget."""

import pytest

from moex_spread_lab.core.w0 import W0Error
from moex_spread_lab.proof import landscape, proof_kernel, proof_search
from moex_spread_lab.proof.landscape import Axis, Landscape
from moex_spread_lab.proof.pair_payload import TRIALS_PER_STRATEGY, budget
from moex_spread_lab.proof.proof_kernel import TuningOptions, _suggest_point, run_tuning
from moex_spread_lab.proof.proof_search import _tune as facade_tune


def test_seeded_trials_preserve_bounds_winner_and_progress():
    axes = {
        "window": Axis(3, 15, 1),
        "entry_z": Axis(0.5, 1.5, 0.1),
        "exit_z": Axis(0, 1.0, 0.1),
    }
    seed = {"window": 8, "entry_z": 1.0, "exit_z": 0.5, "quantity": 1}

    def objective(p):
        return {
            "utility": 100
            - abs(p["window"] - 9) * 3
            - abs(p["entry_z"] - 1.2) * 10
            - abs(p["exit_z"] - 0.4) * 10
        }

    options = TuningOptions(
        trials=6,
        on_progress=None,
        random_seed=42,
        seed_label="regression",
    )
    first = run_tuning(Landscape(axes, objective), seed, axes, 11, options)
    progress = []
    replay = run_tuning(
        Landscape(axes, objective),
        seed,
        axes,
        11,
        TuningOptions(
            **{
                **options.__dict__,
                "on_progress": lambda done, total: progress.append((done, total)),
            }
        ),
    )
    best, count, attempts = first
    assert attempts == replay[2]
    assert best == replay[0]
    assert count == 6
    assert progress == [(i, 6) for i in range(1, 7)]
    assert all(
        3 <= p["window"] <= 9 and abs(p["exit_z"]) < p["entry_z"] and p["quantity"] == 1
        for p in attempts
    )
    scores = [objective(point)["utility"] for point in attempts]
    assert best in [
        point for point, score in zip(attempts, scores, strict=True) if score == max(scores)
    ]
    assert seed == {"window": 8, "entry_z": 1.0, "exit_z": 0.5, "quantity": 1}
    assert facade_tune is run_tuning


def test_pruned_trials_and_seed_tie_break_are_unchanged():
    axes = {"window": Axis(3, 10, 1)}
    seed = {"window": 5}
    best, count, attempts = run_tuning(
        Landscape(axes, lambda _: {"utility": None}),
        seed,
        axes,
        12,
        TuningOptions(trials=4, on_progress=None, random_seed=4, seed_label=None),
    )
    assert best is None and count == len(attempts) == 4
    best, count, attempts = run_tuning(
        Landscape(axes, lambda _: {"utility": None, "rank_score": 1}),
        seed,
        axes,
        12,
        TuningOptions(trials=4, on_progress=None, random_seed=4, seed_label=None),
    )
    assert best == seed and count == len(attempts) == 4


def test_suggest_point_clamps_to_the_step_grid_and_keeps_fixed_seed_keys():
    import rustuna

    axes = {"entry_z": Axis(1.0, 2.0, 0.2), "exit_z": Axis(0.0, 1.8, 0.2)}
    seed = {"entry_z": 1.4, "exit_z": 0.4, "quantity": 3}
    bounds = {"entry_z": 2.0, "exit_z": 1.8}
    study = rustuna.create_study(
        direction="maximize",
        sampler=rustuna.samplers.TPESampler(seed=7, n_startup_trials=8, multivariate=True),
    )
    study.enqueue_trial({"entry_z": 1.2, "exit_z": 1.0})
    point = _suggest_point(study.ask(), seed, axes, bounds)
    assert point == {"entry_z": 1.2, "exit_z": 1.0, "quantity": 3}
    assert seed == {"entry_z": 1.4, "exit_z": 0.4, "quantity": 3}


def test_signed_exit_and_expanding_window_keep_static_tpe_values(monkeypatch):
    import rustuna

    studies = []
    create = rustuna.create_study
    monkeypatch.setattr(
        rustuna,
        "create_study",
        lambda **kw: studies.append(create(**kw)) or studies[-1],
    )
    axes = {
        "lookback": Axis(0, 80, 1, "int"),
        "entry_z": Axis(0.5, 5.0, 0.1),
        "exit_z": Axis(-4.0, 4.0, 0.1),
    }
    seed = {"lookback": 0, "entry_z": 5.0, "exit_z": -4.0}
    best, count, attempts = run_tuning(
        Landscape(axes, lambda point: {"utility": 1.0 if point == seed else 0.0}),
        seed,
        axes,
        100,
        TuningOptions(24, None, 13, None, 4),
    )
    (study,) = studies
    assert study.sampler.support_joint_sampling is True
    assert len({repr(sorted(trial.distributions.items())) for trial in study.trials}) == 1
    assert count == len(attempts) == 24
    assert attempts[0] == seed
    assert best == seed
    assert all(point["lookback"] != 1 for point in attempts)
    assert all(abs(point["exit_z"]) < point["entry_z"] for point in attempts)

    zero_study = rustuna.create_study(
        direction="maximize",
        sampler=rustuna.samplers.TPESampler(seed=17, n_startup_trials=0, multivariate=True),
    )
    zero_study.enqueue_trial({"lookback": 0, "entry_z": 2.0, "exit_z": 0.0})
    zero_point = _suggest_point(
        zero_study.ask(),
        seed,
        axes,
        {"lookback": 80, "entry_z": 5.0, "exit_z": 4.0},
    )
    assert zero_point["lookback"] == 0
    assert zero_point["exit_z"] == 0.0


def test_threshold_distributions_are_static_and_multivariate_tpe_is_enabled(monkeypatch):
    """#478: identical distributions in every trial; exit_z is projected below entry_z."""
    import rustuna

    studies = []
    create = rustuna.create_study
    monkeypatch.setattr(
        rustuna,
        "create_study",
        lambda **kw: studies.append(create(**kw)) or studies[-1],
    )
    axes = {"entry_z": Axis(0.5, 2.0, 0.1), "exit_z": Axis(0.0, 1.5, 0.1)}
    land = Landscape(axes, lambda p: {"utility": p["entry_z"] - abs(p["exit_z"] - 0.3)})
    options = TuningOptions(trials=24, on_progress=None, random_seed=5, seed_label=None)
    options = TuningOptions(**{**options.__dict__, "startup_trials": 4})
    _, _, attempts = run_tuning(land, {"entry_z": 1.0, "exit_z": 0.5}, axes, 50, options)
    (study,) = studies
    assert study.sampler.support_joint_sampling is True
    assert len({repr(sorted(t.distributions.items())) for t in study.trials}) == 1
    assert all(0.0 <= p["exit_z"] <= round(p["entry_z"] - 0.1, 6) for p in attempts)


@pytest.mark.parametrize(
    ("seed", "enqueued"),
    [
        # on the raw entry grid but below the shifted floor 0.5 (crashed before #478)
        ({"entry_z": 0.3, "exit_z": 0.3}, False),
        ({"entry_z": 0.5, "exit_z": 0.3}, True),
        ({"entry_z": 1.0, "exit_z": 0.95}, False),  # off the exit grid
    ],
)
def test_seed_is_enqueued_only_inside_the_effective_shifted_space(seed, enqueued):
    """#478: entry_z starts one step above the lowest exit_z (0.3 + 0.2 = 0.5 here)."""
    axes = {"entry_z": Axis(0.1, 1.5, 0.2), "exit_z": Axis(0.3, 1.5, 0.1)}
    land = Landscape(axes, lambda p: {"utility": 1.0})
    options = TuningOptions(trials=1, on_progress=None, random_seed=3, seed_label=None)
    _, _, attempts = run_tuning(land, seed, axes, 50, options)
    assert (attempts[0] == seed) is enqueued
    assert attempts[0]["entry_z"] >= 0.5


@pytest.mark.parametrize(
    ("seed", "check"),
    [
        ({"lookback": 25, "entry_z": 1.0}, lambda p: 5 <= p["lookback"] <= 10),
        ({"lookback": 6, "entry_z": 0.7}, lambda p: p["entry_z"] in (0.5, 1.0, 1.5, 2.0)),
    ],
)
def test_run_tuning_skips_a_seed_outside_the_train_bound_or_step_grid(seed, check):
    axes = {"lookback": Axis(5, 30, 1), "entry_z": Axis(0.5, 2.0, 0.5)}
    land = Landscape(axes, lambda p: {"utility": float(p["lookback"]) + p["entry_z"]})
    options = TuningOptions(trials=3, on_progress=None, random_seed=11, seed_label=None)
    best, count, attempts = run_tuning(land, seed, axes, 12, options)
    assert count == 3
    assert all(check(point) for point in attempts)
    assert best in attempts


def test_kernel_and_search_reexport_landscape_api():
    assert proof_kernel.Landscape is proof_search.Landscape is landscape.Landscape
    assert proof_search._lamps is landscape._lamps
    assert proof_kernel._ordered is proof_search._ordered is landscape.ordered
    assert (proof_search.GREEN, proof_search.AMBER) == (landscape.GREEN, landscape.AMBER)


def test_lamps_progress_preserves_profiles_and_skips_cached_probes():
    axes = {"entry_z": Axis(0.5, 2.0, 0.1), "exit_z": Axis(0.0, 1.5, 0.1)}
    center = {"entry_z": 1.0, "exit_z": 0.9}
    calls = []

    def evaluate(point):
        calls.append(point.copy())
        if point["entry_z"] == 1.2:
            raise W0Error("unavailable")
        return {"utility": 10.0}

    land = landscape.Landscape(axes, evaluate)
    land.measure(center)
    events = []
    result = landscape._lamps(
        land, center, on_progress=lambda done, total: events.append((done, total))
    )
    assert events == [(1, 4), (2, 4), (3, 4), (4, 4)]
    assert len(calls) == 5
    assert result == landscape._lamps(land, center)
    assert len(calls) == 5
    assert result["fields"]["entry_z"]["neighbors"][1]["reason"] == "unavailable"
    assert all(abs(p["exit_z"]) < p["entry_z"] for p in calls)
    blocked = landscape._lamps(
        land, center, reason="blocked", on_progress=lambda *_: events.append(None)
    )
    assert all(field["reason"] == "blocked" for field in blocked["fields"].values())
    assert len(events) == 4


def test_default_budget_is_the_production_value(monkeypatch):
    monkeypatch.delenv("MOEX_UI_SMOKE_TRIALS", raising=False)
    monkeypatch.setenv("MOEX_OFFLINE_ONLY", "1")
    assert budget() == TRIALS_PER_STRATEGY


def test_offline_smoke_may_lower_the_budget(monkeypatch):
    monkeypatch.setenv("MOEX_OFFLINE_ONLY", "1")
    monkeypatch.setenv("MOEX_UI_SMOKE_TRIALS", "12")
    assert budget() == 12


def test_budget_is_ignored_without_the_offline_contract(monkeypatch):
    monkeypatch.setenv("MOEX_OFFLINE_ONLY", "0")
    monkeypatch.setenv("MOEX_UI_SMOKE_TRIALS", "12")
    assert budget() == TRIALS_PER_STRATEGY


@pytest.mark.parametrize("value", ["0", "-5", "many", "", "100000"])
def test_invalid_or_upward_values_fall_back_to_the_production_budget(monkeypatch, value):
    monkeypatch.setenv("MOEX_OFFLINE_ONLY", "1")
    monkeypatch.setenv("MOEX_UI_SMOKE_TRIALS", value)
    assert budget() == TRIALS_PER_STRATEGY
