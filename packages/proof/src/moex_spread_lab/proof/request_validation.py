"""Validate search requests and build compact window identities and results."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, cast

from moex_spread_lab.accounting.position_sizing import AUTO_SIZING
from moex_spread_lab.core.constants import MAX_SLIPPAGE_TICKS
from moex_spread_lab.core.universe import CALENDAR_UNIVERSE, PAIR_UNIVERSE
from moex_spread_lab.core.w0 import W0Error

from .landscape import Axis, ordered
from .strategy_catalog import get_strategy_axes, get_strategy_registry

if TYPE_CHECKING:
    from moex_spread_lab.core.settings import ResearchSettings
    from moex_spread_lab.strategies import StrategyRegistry

_Request = dict[str, Any]
_Axes = dict[str, Axis]

# Execution knobs accepted from a request only so their values can be range-checked.
# They are never search axes: slippage is one immutable global settings value and a
# contract quantity cannot be requested at all.
EXECUTION_FIELDS: _Axes = {
    "slippage_ticks": Axis(0, MAX_SLIPPAGE_TICKS, 0.5),
}


def identity(request: Mapping[str, Any]) -> dict[str, str]:
    u = request.get("universe", CALENDAR_UNIVERSE)
    t: dict[str, Any] = {"universe": u, "pair": request.get("pair")}
    if u == CALENDAR_UNIVERSE:
        t["asset"] = request.get("asset")
    if u not in (PAIR_UNIVERSE, CALENDAR_UNIVERSE) or not all(
        isinstance(v, str) and 0 < len(v) <= 80 for v in t.values()
    ):
        raise W0Error("Некорректный идентификатор окна.")
    return cast(dict[str, str], t)


def compact_result(proof: Mapping[str, Any]) -> dict[str, Any]:
    summary = proof["summary"]
    result: dict[str, Any] = {
        "status": "measured",
        "selection": proof["selection"],
        "run_id": proof["run_id"],
        "trades": summary["trades"],
        "closed_trades": summary["closed_trades"],
        "open_positions": summary["open_positions"],
        "annualized_excess_pp": proof["evaluation"]["result"].get("annualized_excess_pp"),
        "evaluation": proof["evaluation"],
        "window": proof["window"],
        "execution_reference": proof.get("execution_reference", False),
    }
    # Additive and only when present: full-history and calendar results keep their exact shape.
    provenance: Mapping[str, Any] = proof.get("provenance") or {}
    if provenance.get("liquid_window") is not None:
        result["liquid_window"] = provenance["liquid_window"]
    return result


def check_sizing_request(request: Mapping[str, Any]) -> None:
    """Reject sizing modes a request-scoped replay cannot honour."""
    if request.get("sizing") not in (None, AUTO_SIZING):
        raise W0Error("Неизвестный режим расчёта размера позиции.")
    if request.get("quantity") is not None:
        raise W0Error(
            "Фиксированное количество контрактов не поддерживается: размер всегда по свободному капиталу."
        )


def _validate_options(request: _Request) -> None:
    if "optimize_strategy" in request and type(request["optimize_strategy"]) is not bool:
        raise W0Error("optimize_strategy: укажите true или false.")
    if "price_fill" in request and request["price_fill"] not in (
        "next_open",
        "next_close",
        "reference_same_bar",
    ):
        raise W0Error("Неизвестное исполнение ценовых стратегий.")
    if request.get("optimize_strategy") and request.get("fill", "reference_same_bar") not in (
        "next_open",
        "next_close",
        "reference_same_bar",
        "same_day_settlement",
    ):
        raise W0Error("Неизвестное исполнение.")
    check_sizing_request(request)


def _validate_parameters(request: _Request, registry: StrategyRegistry | None) -> None:
    strategy = request.get("strategy", "zscore_mean_reversion")
    strategy_axes = get_strategy_axes(registry)
    if not isinstance(strategy, str) or strategy not in strategy_axes:
        raise W0Error("Неизвестная стратегия подбора")
    params: object = request.get("parameters", {})
    axes = strategy_axes[strategy]
    if not isinstance(params, dict) or cast(dict[str, Any], params).keys() - axes.keys():
        raise W0Error("Переданы параметры другой стратегии")
    typed_params = cast(dict[str, Any], params)
    domains = axes | EXECUTION_FIELDS
    values: dict[str, Any] = {
        **typed_params,
        **{k: request[k] for k in EXECUTION_FIELDS if k in request},
    }
    for name, value in values.items():
        axis = domains[name]
        if not axis.contains(value):
            raise W0Error(f"{name}: допустимый диапазон {axis.low}–{axis.high}")
    if not ordered(typed_params):
        raise W0Error("Порог выхода должен быть меньше порога входа по модулю")
    mean_reversion_axes = "entry_z" in axes and "exit_z" in axes
    if mean_reversion_axes and any(typed_params.get(name) == 1 for name in ("lookback", "window")):
        raise W0Error("lookback/window: используйте 0 или не менее 2 наблюдений")


def validate(request: object, *, registry: StrategyRegistry | None = None) -> None:
    if not isinstance(request, dict):
        raise W0Error("Выбор должен быть объектом.")
    checked = cast(dict[str, Any], request)
    _validate_options(checked)
    _validate_parameters(checked, registry)


def validate_search_starts(raw: Mapping[str, Any]) -> None:
    """Validate settings against the live plugin schemas, without a core dependency."""
    from moex_spread_lab.strategies.parameter_validation import validate_parameter_map

    registry = get_strategy_registry()
    for strategy, params in raw.items():
        if strategy not in registry:
            raise W0Error(f"Неизвестная стратегия начальных параметров: {strategy}")
        validate_parameter_map(params, registry.get(strategy).parameter_schema())


def search_start(request: _Request, settings: ResearchSettings | None = None) -> _Request:
    """Automatic search starts from settings constants, never the editor draft."""
    strategy = request.get("strategy", "zscore_mean_reversion")
    axes = get_strategy_axes().get(strategy) if isinstance(strategy, str) else None
    params = request.get("parameters", {})
    if axes is None or not isinstance(params, dict) or params.keys() - axes.keys():
        return request  # Malformed and foreign API parameters still reject.
    configured: Mapping[str, Mapping[str, Any]] = (
        settings.search_start_parameters if settings is not None else {}
    )
    if settings is not None:
        from .search_configuration import validate_search_settings

        validate_search_settings(settings)
    else:
        validate_search_starts(configured)
    defaults = {s.name: s.default for s in get_strategy_registry().get(strategy).parameter_schema()}
    return {**request, "parameters": {**defaults, **configured.get(strategy, {})}}
