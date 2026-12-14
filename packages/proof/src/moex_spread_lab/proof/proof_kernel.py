"""Bounded Rustuna search and local, one-field-at-a-time diagnostics for execution proof.

The sampler proposes strategy parameters, never execution assumptions. The same proof
simulators evaluate proposals, sensitivity probes and the displayed portfolio.
"""

from __future__ import annotations

import hashlib
import math
import secrets
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from functools import cached_property
from typing import Any, cast

import rustuna

from moex_spread_lab.core.constants import (
    DEFAULT_OPTUNA_STARTUP_TRIALS,
    PROOF_MIN_SESSIONS,
    PROOF_SEED,
    PROOF_TRIALS,
)
from moex_spread_lab.core.settings import (
    EvaluationSplit,
    ResearchSettings,
)
from moex_spread_lab.core.timeframes import get_timeframe as get_timeframe
from moex_spread_lab.core.w0 import W0Error, run_id
from moex_spread_lab.strategies.funding_carry.study import CarryStrategyError

from .evaluation import METHOD, annualize, annualize_twr, excess_curve
from .evaluation import account_checks as account_checks
from .evaluation import annualized_returns as _annualized_returns
from .evaluation import matched_period_excess as _matched_period_excess
from .evaluation import missing_exposure as _missing_exposure
from .evaluation import period_evaluation as _period_evaluation
from .landscape import Axis, Landscape, valid_mean_reversion_point
from .landscape import ordered as _ordered
from .request_validation import EXECUTION_FIELDS as EXECUTION_FIELDS
from .request_validation import compact_result as compact_result
from .request_validation import identity
from .request_validation import validate as _validate
from .service import reference_eval as reference_eval
from .service import shared_mark as _mark
from .strategy_catalog import get_strategy_axes as get_strategy_axes
from .worker_metrics import measure_phase as measure_phase

_identity = identity
_excess_curve = excess_curve

_Obj = dict[str, Any]
_Axes = dict[str, Axis]
_Marks = dict[str, float]

_Summary = tuple[float, float, float, float, float, float, bool, bool]

UNEXPOSED_REASON = "Открытого спреда не было на обучении."


def _blocked(metrics: _Obj, reasons: list[str]) -> _Obj:
    return {**metrics, "rank_score": None, "utility": None, "reason": " ".join(reasons)}


def _clean_zero(value: float) -> float:
    return 0.0 if value == 0.0 else value


def _metrics(
    net: float,
    hurdle: float,
    excess: float,
    train: float,
    rate: float,
    validation: float | None,
) -> _Obj:
    return {
        "net_rub": _clean_zero(round(net, 2)),
        "lqdt_on_margin_rub": _clean_zero(round(hurdle, 2)),
        "train": _clean_zero(round(train, 6)),
        "validation": _clean_zero(round(validation, 6)) if validation is not None else None,
        "excess_rub": _clean_zero(round(excess, 2)),
        "rub_per_session": _clean_zero(round(rate, 6)),
    }


def measure_scalar_train(
    proof: _Obj,
    marks: _Marks,
    split: EvaluationSplit,
    settings: ResearchSettings,
) -> _Obj:
    """Score one metrics-only training replay; missing evidence is never a zero."""
    if reason := admission(proof):
        return {"utility": None, "reason": reason}
    summary: _Summary = proof["_scalar_train_summary"]
    _initial, _p0, end_price, end_wealth, end_cum_net, start_wealth, _shortfall, exposed = summary
    start, end = split.training[0], split.training[-1]
    anchor = marks.get(start)
    open_wealth = float(proof.get("_scalar_train_open_wealth", start_wealth))
    net_change = end_cum_net - float(proof.get("_scalar_train_open_cum_net", 0.0))
    hurdle = float(proof.get("_scalar_train_hurdle", 0.0))
    open_topup_h = float(proof.get("_scalar_train_open_topup_hurdle", 0.0))
    end_topup_h = float(proof.get("_scalar_train_end_topup_hurdle", 0.0))
    train_x = _matched_period_excess(
        end_wealth, open_wealth, end_topup_h, open_topup_h, anchor, end_price
    )
    train_rate = train_x / len(split.training)
    if not all(math.isfinite(v) for v in (train_rate, train_x, hurdle)):
        return {"utility": None, "reason": "Нет конечной оценки результата."}
    metrics = _metrics(net_change, hurdle, train_x, train_rate, train_rate, None)
    reasons = [] if exposed else [UNEXPOSED_REASON]
    twr_info = proof.get("_scalar_train_twr")
    if anchor is None or not all(math.isfinite(v) and v > 0 for v in (anchor, end_price)):
        annual: dict[str, float] | str = "Непригодная отметка LQDT в расчётном периоде."
    elif twr_info is not None and twr_info[1]:
        annual = annualize_twr(twr_info[0], anchor, end_price, start, end)
    else:
        # The strategy opens at its wealth on the first training day — the same
        # anchor as the benchmark — so a ledger that compounded in LQDT before
        # training does not inflate the excess of an idle book.
        annual = annualize(start_wealth, end_wealth, anchor, end_price, start, end)
    if isinstance(annual, str):
        return _blocked(metrics, [*reasons, annual])
    score = annual["annualized_excess_pp"]
    return {
        **metrics,
        **annual,
        "rank_score": score,
        "utility": None if reasons else score,
        **({"reason": " ".join(reasons)} if reasons else {}),
    }


SEED = PROOF_SEED


def clamped_case[WindowT](
    window_factory: Callable[..., WindowT],
    service: Any,
    native: dict[str, Any],
    strategy_axes: Mapping[str, Any],
    *tail: Any,
) -> WindowT:
    """Clamp the seed to the strategy axes, retrying ``funding_only`` with lookback 5."""
    strategy = cast(str, native["strategy"])
    initial: dict[str, Any] = dict(cast(Mapping[str, Any], native["parameters"]))
    for name, axis in strategy_axes[strategy].items():
        if name in initial:
            initial[name] = min(axis.high, max(axis.low, initial[name]))
    try:
        return window_factory(service, {**native, "parameters": initial}, *tail)
    except CarryStrategyError:
        if strategy != "funding_only" or initial["lookback"] == 5:
            raise
        return window_factory(service, {**native, "parameters": {"lookback": 5}}, *tail)


def resolve_seed(configured: int | None) -> int:
    """Turn the global seed preference into the base seed of this run.

    0 means "no fixed seed": every run draws a fresh base seed; any other value
    is used verbatim, so every random choice of the run stays reproducible.
    """
    if configured is None:
        return SEED
    if type(configured) is not int or configured < 0:
        raise W0Error("Сид должен быть целым неотрицательным числом.")
    if configured == 0:
        return secrets.randbelow(2_147_483_647) + 1
    return configured


def derive_seed(base: int, *parts: object) -> int:
    """Derive a stable child seed from the run's base seed and a label.

    Independent family searches must not share a parameter sequence, yet they
    stay reproducible together: the child seed depends only on base and label.
    """
    digest = hashlib.sha256(
        "|".join([str(base), *(str(part) for part in parts)]).encode("utf-8")
    ).digest()
    return int.from_bytes(digest[:4], "big") or 1


type Numeric = int | float
type Point = dict[str, Numeric]


@dataclass(frozen=True)
class TuningOptions:
    trials: int
    on_progress: Callable[[int, int], None] | None
    random_seed: int | None
    seed_label: object | None
    startup_trials: int = DEFAULT_OPTUNA_STARTUP_TRIALS
    parameter_bounds: Mapping[str, Any] = field(default_factory=dict[str, Any])


def _axis_values(axis: Axis, high: Numeric) -> list[Numeric]:
    upper = min(axis.high, high)
    if axis.low > upper:
        return []
    count = math.floor(round((upper - axis.low) / axis.step, 6) + 1e-9)
    return [
        round(axis.low + index * axis.step)
        if axis.kind == "int"
        else round(axis.low + index * axis.step, 6)
        for index in range(count + 1)
    ]


def _search_space(
    strategy_axes: Mapping[str, Axis], bounds: Mapping[str, Numeric]
) -> dict[str, tuple[Axis, Numeric]]:
    """Return one static Rustuna distribution per axis for the whole TPE study.

    Signed exit suggestions are projected onto the legal side-specific interval after
    sampling. The per-trial distributions themselves never depend on another suggestion.
    """
    space: dict[str, tuple[Axis, Numeric]] = {
        name: (axis, bounds.get(name, axis.high)) for name, axis in strategy_axes.items()
    }
    if "entry_z" in space and "exit_z" in space:
        for name in ("lookback", "window"):
            if name in space:
                axis, high = space[name]
                if not any(value == 0 or value >= 2 for value in _axis_values(axis, high)):
                    raise W0Error(f"{name}: поиск не содержит допустимого окна 0 или не менее 2")
        (entry, entry_high), (exit_axis, exit_high) = space["entry_z"], space["exit_z"]
        exit_values = [
            value for value in _axis_values(exit_axis, exit_high) if abs(value) < entry_high
        ]
        if not exit_values:
            raise W0Error("Пустой диапазон выхода при заданном максимальном пороге входа.")
        min_abs_exit = min(abs(value) for value in exit_values)
        steps = max(
            0,
            math.floor(round((min_abs_exit - entry.low) / entry.step, 6)) + 1,
        )
        entry_low = round(entry.low + steps * entry.step, 6)
        if entry_low > entry_high:
            raise W0Error("Пустой диапазон входа после согласования порогов.")
        entry = Axis(entry_low, entry.high, entry.step, entry.kind)
        exit_axis = Axis(exit_values[0], exit_values[-1], exit_axis.step, exit_axis.kind)
        space["entry_z"] = entry, entry_high
        space["exit_z"] = exit_axis, exit_values[-1]
    return space


def _on_grid(axis: Axis, high: Numeric, value: Numeric) -> bool:
    """`value` is a point of the static distribution `axis.low..high` on `axis.step`."""
    grid = (value - axis.low) / axis.step
    return axis.contains(value) and value <= high and math.isclose(grid, round(grid))


def _project_window(value: Numeric, axis: Axis, high: Numeric) -> Numeric:
    candidates = [
        candidate for candidate in _axis_values(axis, high) if candidate == 0 or candidate >= 2
    ]
    if not candidates:
        raise W0Error("lookback/window: поиск не содержит допустимого окна 0 или не менее 2")
    return min(
        candidates,
        key=lambda candidate: (
            abs(candidate - value),
            0 if candidate >= 2 else 1,
            candidate,
        ),
    )


def _project_exit_z(value: Numeric, entry_z: Numeric, axis: Axis, high: Numeric) -> Numeric:
    candidates = [candidate for candidate in _axis_values(axis, high) if abs(candidate) < entry_z]
    if not candidates:
        raise W0Error("Пустой диапазон выхода при заданном пороге входа.")
    sign = -1 if value < 0 else 1
    return min(
        candidates,
        key=lambda candidate: (
            abs(candidate - value),
            0 if candidate == 0 or (candidate < 0) == (sign < 0) else 1,
            abs(candidate),
        ),
    )


def _suggest_point(
    trial: rustuna.Trial,
    seed: Mapping[str, Numeric],
    strategy_axes: Mapping[str, Axis],
    bounds: Mapping[str, Numeric],
) -> Point:
    point: Point = dict(seed)
    space = _search_space(strategy_axes, bounds)
    for name, (axis, high) in space.items():
        point[name] = axis.suggest(trial, name, high)
    if "entry_z" in space and "exit_z" in space:
        for name in ("lookback", "window"):
            if name in space:
                axis, high = space[name]
                point[name] = _project_window(point[name], axis, high)
    if "entry_z" in space and "exit_z" in space:
        exit_axis, exit_high = space["exit_z"]
        point["exit_z"] = _project_exit_z(point["exit_z"], point["entry_z"], exit_axis, exit_high)
    return point


@measure_phase("search_trials")
def run_tuning(
    land: Landscape,
    seed: Mapping[str, Numeric],
    strategy_axes: Mapping[str, Axis],
    train_size: int,
    options: TuningOptions,
) -> tuple[Point | None, int, list[Point]]:
    """Maximize the measured center; stability is descriptive, never a veto or a tie breaker."""
    from .search_configuration import restrict_axes

    strategy_axes = restrict_axes(strategy_axes, options.parameter_bounds)
    base = resolve_seed(options.random_seed)
    if options.seed_label is not None:
        base = derive_seed(base, options.seed_label)
    study = rustuna.create_study(
        direction="maximize",
        sampler=rustuna.samplers.TPESampler(
            seed=base,
            n_startup_trials=options.startup_trials,
            multivariate=True,
        ),
    )
    bounds: dict[str, Numeric] = {
        name: min(axis.high, train_size - 2) if name in ("lookback", "window") else axis.high
        for name, axis in strategy_axes.items()
    }
    if any(bounds[k] < a.low for k, a in strategy_axes.items()):
        raise W0Error("Пустой диапазон поиска после ограничения обучающей выборкой.")
    space = _search_space(strategy_axes, bounds)
    # Enqueue only a seed inside the effective (shifted, static) distributions.
    if (
        valid_mean_reversion_point(seed)
        and _ordered(seed)
        and all(_on_grid(axis, high, seed[k]) for k, (axis, high) in space.items())
    ):
        study.enqueue_trial({k: seed[k] for k in strategy_axes})
    best: Point | None = None
    best_score = -math.inf
    attempts: list[Point] = []
    for idx in range(options.trials):
        trial = study.ask()
        point = _suggest_point(trial, seed, strategy_axes, bounds)
        measured = land.measure(point)
        raw_score = measured.get("rank_score", measured["utility"])
        if raw_score is None:
            study.tell(trial.number, state=rustuna.trial.TrialState.PRUNED)
        else:
            assert isinstance(raw_score, (int, float))
            score = float(raw_score)
            study.tell(trial.number, score)
            if score > best_score or (score == best_score and point == seed):
                best, best_score = point, score
        attempts.append(point)
        if options.on_progress is not None:
            options.on_progress(idx + 1, options.trials)
    return best, options.trials, attempts


def _measure(
    proof: _Obj,
    marks: _Marks,
    split: EvaluationSplit,
    settings: ResearchSettings,
) -> _Obj:
    """Measure a continuous ledger; the last training mark is validation's opening balance."""
    if "_scalar_train_summary" in proof and not split.validation:
        return measure_scalar_train(proof, marks, split, settings)
    if reason := admission(proof):
        return {"utility": None, "reason": reason}
    net_change, hurdle, train_x, result_x = _period_evaluation(proof, marks, split)
    train_rate = train_x / len(split.training)
    rate: float = train_rate
    validation_rate: float | None = None
    segments = [("на обучении", split.training)]
    if split.validation:
        rate = validation_rate = result_x / len(split.validation)
        segments.append(("на проверке", split.validation))
    if not all(math.isfinite(v) for v in (train_rate, rate, result_x, hurdle)):
        return {"utility": None, "reason": "Нет конечной оценки результата."}
    # Descriptive P&L is separate from eligibility: a flat, unexposed book is not a plateau.
    metrics = _metrics(net_change, hurdle, result_x, train_rate, rate, validation_rate)
    missing, reasons = _missing_exposure(proof, segments, split)
    try:
        annual = _annualized_returns(proof, marks, split)
    except W0Error as exc:
        return _blocked(metrics, [*reasons, str(exc)])
    annual.pop("cash_shortfall", None)
    # An honestly inactive book holds LQDT: include its zero in the fixed denominator.
    # It is not evidence of a stable trading neighborhood. A risk/data failure is NOT zero.
    # The measured excess over LQDT is the score; risk limits never veto a candidate.
    score = annual["annualized_excess_pp"]
    return {
        **metrics,
        **annual,
        "rank_score": score,
        "utility": None if missing else score,
        **({"reason": " ".join(reasons)} if reasons else {}),
    }


def admission(proof: _Obj) -> str | None:
    if proof["window"].get("has_volume_observations") is False:
        return "Нет наблюдений с положительным объёмом обеих ног."
    if (
        proof["selection"]["strategy"] == "mean_reversion"
        and proof["instrument"]["family"] == "perpetual_quarterly_same_asset"
        and get_timeframe(proof["selection"].get("timeframe", "1d")).supports_funding_strategy
        and not proof["provenance"].get("near_funding_history_sha256")
    ):
        return "Нет полного ряда SWAPRATE."
    return None


TRIALS = PROOF_TRIALS
MIN_SESSIONS = PROOF_MIN_SESSIONS


class StudyWindow:
    """One independent account, its own dated split, inputs shared by all parameter trials."""

    def __init__(
        self,
        service: Any,
        request: dict[str, Any],
        settings: ResearchSettings,
        benchmark: tuple[list[str], dict[str, float]],
        calendar: Any = None,
        registry: Any = None,
    ) -> None:
        self.request = request
        self.settings = settings
        self.replay: Callable[..., _Obj] = service.prepare(
            request, calendar=calendar, settings=settings
        )
        # `full` is a cached_property: the expensive seed proof is built once, on
        # first access, and reused for the report winner instead of per trial.
        selection = self.full["selection"]
        self.strategy_axes: _Axes = get_strategy_axes(registry)[selection["strategy"]]
        self.axes: _Axes = self.strategy_axes
        self.seed: dict[str, float] = {k: selection["parameters"][k] for k in self.strategy_axes}
        if not _ordered(self.seed):
            raise W0Error("Порог выхода должен быть ниже порога входа")
        days = [r["date"] for r in self.full["series"]]
        self.split: EvaluationSplit = EvaluationSplit.from_dates(days, settings.validation_percent)
        self.train: EvaluationSplit = EvaluationSplit.from_dates(self.split.training, 0)
        dates, prices = benchmark
        if not dates or dates[0] > self.train.training[0]:
            raise W0Error("Нет отметки LQDT на начало истории.")
        self.marks: _Marks = {
            r["date"]: _mark(dates, prices, r.get("benchmark_mark_date") or r["date"][:10])
            for r in self.full["ledger"]
        }

        def evaluate(point: dict[str, float]) -> _Obj:
            return _measure(self.proof(point, training=True), self.marks, self.train, self.settings)

        self.fit: Landscape = Landscape(self.axes, evaluate)

    @cached_property
    def full(self) -> _Obj:
        return self.replay(self.request)

    def proof(self, point: Mapping[str, float], *, training: bool) -> _Obj:
        prefix = training and bool(self.split.validation)
        if point == self.seed and not prefix:
            return self.full
        req: _Obj = {
            **self.request,
            "parameters": {k: point[k] for k in self.strategy_axes},
        }
        through = (
            self.train.training[-1]
            if prefix
            else self.full["series"][-1]["date"]
            if training
            else None
        )
        metrics_only = training and not reference_eval()
        scalar_summary = (self.train.training[0], self.train.training[-1]) if metrics_only else None
        return self.replay(
            req,
            through=through,
            metrics_only=metrics_only,
            scalar_summary=scalar_summary,
        )

    def lamp_warning(self) -> str | None:
        n = len(self.split.training)
        if n < MIN_SESSIONS:
            return f"Недостаточно истории для оценки устойчивости: {n} из {MIN_SESSIONS} наблюдений на обучении."
        return None

    def admission(self, min_observations: int = 2) -> str | None:
        n = len(self.split.training)
        for k in ("lookback", "window"):
            if k in self.strategy_axes:
                min_observations = max(min_observations, int(self.strategy_axes[k].low) + 2)
        if n < min_observations:
            return f"Недостаточно наблюдений на обучении: {n} из {min_observations} для допустимого окна сигнала."
        probe = dict(self.seed)
        if "lookback" in probe:
            probe["lookback"] = min(probe["lookback"], len(self.split.training) - 2)
        return admission(self.proof(probe, training=True))

    @measure_phase("final_report")
    def report(self, point: Mapping[str, float]) -> _Obj:
        p = self.proof(point, training=False)
        measured = _measure(p, self.marks, self.split, self.settings)
        evaluation: _Obj = {
            **self.settings.metadata(),
            **self.split.metadata(),
            "execution_reference": p.get("execution_reference", False),
            "account_checks": account_checks(p),
            "result": {k: v for k, v in measured.items() if k not in ("utility", "rank_score")},
        }
        return {
            **p,
            "proof_run_id": p["run_id"],
            "evaluation": evaluation,
            "run_id": run_id({"policy": METHOD, "proof": p["run_id"], **evaluation}),
        }


measure = _measure
tune = run_tuning
validate = _validate
