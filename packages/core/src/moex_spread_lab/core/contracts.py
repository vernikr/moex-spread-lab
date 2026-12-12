"""Typed contracts and plugin protocols shared across MOEX Spread Lab workspace packages."""

from __future__ import annotations

import math
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Literal, Protocol, cast, runtime_checkable

from moex_spread_lab.core.constants import (
    DEFAULT_FAR_POINT_VALUE_RUB,
    DEFAULT_INITIAL_CAPITAL_RUB,
    DEFAULT_SLIPPAGE_TICKS,
    GRID_SNAP_EPSILON,
)

from .settings import ResearchSettings


def _shape_errors(spec: ParameterSpec) -> list[str]:
    errors: list[str] = []
    name = cast(object, spec.name)
    if not isinstance(name, str) or not name.strip():
        errors.append("name must be a non-empty string")
    label = cast(object, spec.label_ru)
    if not isinstance(label, str):
        errors.append("label_ru must be a string")
    if spec.kind not in ("int", "float"):
        errors.append("kind must be 'int' or 'float'")
    if type(spec.tunable) is not bool:
        errors.append("tunable must be a bool")
    steps = cast(object, spec.lamp_steps)
    if not isinstance(steps, tuple) or any(
        type(step) is not int for step in cast(tuple[object, ...], steps)
    ):
        errors.append("lamp_steps must be a tuple of ints")
    return errors


def _finite_number(value: object) -> bool:
    if type(value) not in (int, float):
        return False
    try:
        return math.isfinite(cast(float, value))
    except OverflowError:
        # An arbitrary-precision int may not be representable as float64. Keep
        # the public declaration error typed instead of leaking OverflowError.
        return False


def _bounded_errors(spec: ParameterSpec) -> list[str]:
    bounded: tuple[tuple[str, object], ...] = (
        ("min_value", spec.min_value),
        ("max_value", spec.max_value),
        ("step", spec.step),
        ("default", spec.default),
    )
    errors = [
        f"{label} must be a finite number" for label, value in bounded if not _finite_number(value)
    ]
    if errors:
        return errors
    if spec.min_value > spec.max_value:
        errors.append("min_value must not exceed max_value")
    if spec.step <= 0:
        errors.append("step must be greater than zero")
    if not spec.min_value <= spec.default <= spec.max_value:
        errors.append("default must lie within [min_value, max_value]")
    if spec.kind == "int":
        errors.extend(
            f"{label} must be integral for kind='int'"
            for label, value in bounded
            if int(value) != value
        )
    return errors


@dataclass(frozen=True)
class ParameterSpec:
    """Declarative numeric parameter specification for a registered strategy plugin."""

    name: str
    label_ru: str
    kind: Literal["int", "float"]
    default: int | float
    min_value: int | float
    max_value: int | float
    step: int | float
    tunable: bool = True
    lamp_steps: tuple[int, ...] = (-2, -1, 1, 2)

    def __post_init__(self) -> None:
        errors = [
            *_shape_errors(self),
            *(_bounded_errors(self) if self.kind in ("int", "float") else []),
        ]
        if errors:
            raise ValueError("Invalid ParameterSpec: " + "; ".join(errors))

    def contains(self, value: Any) -> bool:
        if type(value) not in (int, float):
            return False
        try:
            finite = math.isfinite(value)
        except OverflowError:
            finite = True  # a plain int too large for float64 is a finite integer
        if not finite:
            return False
        if self.kind == "int" and type(value) is not int:
            return False
        if not self.min_value <= value <= self.max_value:
            return False
        grid = (value - self.min_value) / self.step
        return math.isclose(grid, round(grid), rel_tol=0.0, abs_tol=GRID_SNAP_EPSILON)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "label_ru": self.label_ru,
            "kind": self.kind,
            "default": self.default,
            "min_value": self.min_value,
            "max_value": self.max_value,
            "step": self.step,
            "tunable": self.tunable,
            "lamp_steps": list(self.lamp_steps),
        }


@dataclass(frozen=True)
class InstrumentContext:
    """Instrument and timeframe metadata supplied when querying strategy schemas or defaults."""

    universe: str
    pair: str = ""
    asset: str | None = None
    timeframe: str = "1d"
    monthly: bool = False
    convergence: bool = False


@dataclass(frozen=True)
class CompatibilityVerdict:
    """Result of checking whether a strategy can evaluate a given window snapshot."""

    compatible: bool
    reason: str | None = None


@dataclass(frozen=True)
class EntryBandPoint:
    """Causal signal-bar entry thresholds in raw spread price units and % of far leg."""

    date: str
    buy_level: float | None = None
    sell_level: float | None = None
    buy_level_rel: float | None = None
    sell_level_rel: float | None = None


@dataclass(frozen=True)
class WindowSnapshot:
    """Normalized offline market window passed into ``StrategyPlugin`` evaluation."""

    universe: str
    pair: str
    timeframe: str = "1d"
    asset: str | None = None
    rows: tuple[dict[str, Any], ...] | list[dict[str, Any]] = ()
    contracts: Mapping[str, Any] = field(default_factory=dict[str, Any])
    near: str = ""
    far: str = ""
    funding_swaprates: Mapping[str, float] | None = None
    carry_study: Mapping[str, Any] | None = None
    benchmark: Any = None
    cost_profile: Mapping[str, Any] | None = None
    initial_capital_rub: float = DEFAULT_INITIAL_CAPITAL_RUB
    slippage_ticks: float = DEFAULT_SLIPPAGE_TICKS
    native_spread_order: bool = True
    far_point_value_rub: float = DEFAULT_FAR_POINT_VALUE_RUB
    extra: Mapping[str, Any] = field(default_factory=dict[str, Any])

    def truncated(self, count: int) -> WindowSnapshot:
        """Return a causal prefix copy containing only the first ``count`` rows."""
        if count < 0:
            raise ValueError(f"count must be >= 0, got {count!r}")
        prefix_rows = tuple(self.rows[:count])
        prefix_dates = {str(row["date"]) for row in prefix_rows if "date" in row}
        carry_study = self.carry_study
        if carry_study is not None:
            study_rows = carry_study.get("rows")
            if isinstance(study_rows, Sequence) and not isinstance(study_rows, str | bytes):
                carry_study = {
                    **carry_study,
                    "rows": cast(Sequence[Any], study_rows)[:count],
                }
        funding = self.funding_swaprates
        if funding is not None:
            funding = {day: rate for day, rate in funding.items() if day in prefix_dates}
        return replace(
            self,
            rows=prefix_rows,
            carry_study=carry_study,
            funding_swaprates=funding,
        )


@dataclass(frozen=True)
class StrategyIntentRun:
    """Unit-quantity trade intents emitted by a strategy before or alongside funded sizing."""

    strategy_id: str
    fill: str
    parameters: dict[str, Any]
    intents: tuple[dict[str, Any], ...]
    metadata: dict[str, Any] = field(default_factory=dict[str, Any])


@runtime_checkable
class StrategyPlugin(Protocol):
    """Protocol implemented by every isolated strategy subfolder in ``msl-strategies``."""

    strategy_id: str
    family_id: str
    label_ru: str
    short_label_ru: str
    supported_universes: frozenset[str]
    supported_fills: tuple[str, ...]
    requires_daily_bars: bool

    def parameter_schema(
        self, context: InstrumentContext | None = None
    ) -> tuple[ParameterSpec, ...]:
        raise NotImplementedError(context)

    def validate_parameters(
        self, raw: Mapping[str, Any], context: InstrumentContext | None = None
    ) -> dict[str, Any]:
        raise NotImplementedError(context)

    def check_compatibility(
        self, window: WindowSnapshot, settings: ResearchSettings | None = None
    ) -> CompatibilityVerdict:
        raise NotImplementedError(window, settings)

    def evaluate_intents(
        self, window: WindowSnapshot, params: Mapping[str, Any], fill: str
    ) -> StrategyIntentRun:
        raise NotImplementedError(window)

    def compute_entry_bands(
        self,
        series: list[dict[str, Any]],
        params: Mapping[str, Any],
        fill: str,
        *,
        far_point_value_rub: float = DEFAULT_FAR_POINT_VALUE_RUB,
    ) -> list[EntryBandPoint]:
        raise NotImplementedError(far_point_value_rub)


def plugin_proof_adapter(plugin: StrategyPlugin) -> str | None:
    """Return the declared proof-adapter contract id, or ``None`` for a legacy path."""
    return getattr(plugin, "proof_adapter", None)


def plugin_parameter_aliases(plugin: StrategyPlugin) -> Mapping[str, str]:
    """Return the incoming-parameter renames declared by ``plugin`` (possibly empty)."""
    aliases = getattr(plugin, "family_parameter_aliases", None)
    return dict(aliases) if aliases else {}


def plugin_ui_field_order(plugin: StrategyPlugin, default: tuple[str, ...]) -> tuple[str, ...]:
    """Return the declared web form field order, falling back to ``default``."""
    order = getattr(plugin, "ui_field_order", None)
    return tuple(order) if order else default


def plugin_required_asset_capability(plugin: StrategyPlugin) -> str | None:
    """Return the asset capability required by ``plugin`` (e.g. ``"convergence"``), if any."""
    return getattr(plugin, "required_asset_capability", None)


_BUILTIN_PLUGIN_MODULE_PREFIX = "moex_spread_lab.strategies"


def _builtin_strategies_root() -> Any | None:
    """Return the installed strategies package's source directory, if importable."""
    package = sys.modules.get(_BUILTIN_PLUGIN_MODULE_PREFIX)
    spec = getattr(package, "__spec__", None)
    origin = getattr(spec, "origin", None)
    if not isinstance(origin, str) or origin in {"built-in", "frozen"}:
        return None
    try:
        from pathlib import Path

        return Path(origin).resolve().parent
    except (OSError, RuntimeError, ValueError):
        return None


def plugin_is_builtin(plugin: StrategyPlugin) -> bool:
    """True only when the class is actually defined by a module in shipped strategies.

    ``type(plugin).__module__`` is user-controlled metadata. Require a loaded module
    whose origin is inside the strategies package and whose namespace binds this exact
    class object; a third-party entry point cannot become builtin by setting that string.
    This is provenance classification, not a sandbox for executable plugins.
    """
    cls = type(plugin)
    module_name = type.__getattribute__(cls, "__module__")
    if not isinstance(module_name, str) or not (
        module_name == _BUILTIN_PLUGIN_MODULE_PREFIX
        or module_name.startswith(_BUILTIN_PLUGIN_MODULE_PREFIX + ".")
    ):
        return False
    module = sys.modules.get(module_name)
    if module is None or vars(module).get(cls.__name__) is not cls:
        return False
    root = _builtin_strategies_root()
    origin = getattr(getattr(module, "__spec__", None), "origin", None)
    if root is None or not isinstance(origin, str) or origin in {"built-in", "frozen"}:
        return False
    try:
        from pathlib import Path

        return Path(origin).resolve().is_relative_to(root)
    except (OSError, RuntimeError, ValueError):
        return False


def plugin_trust_tier(plugin: StrategyPlugin) -> Literal["builtin", "plugin"]:
    """Return the provenance tier from the plugin's implementation origin.

    A self-declared ``trust_tier`` attribute is deliberately ignored: provenance
    must not be able to overstate verification.
    """
    return "builtin" if plugin_is_builtin(plugin) else "plugin"
