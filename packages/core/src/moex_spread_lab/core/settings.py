"""Persistent research preferences and per-window evaluation periods.

Liquid sub-period selection (issue #602, owner decisions 2026-12-11): the
pair liquidity metric is ``r_t = min(V_A,t, V_B,t) / Q_t`` with the reference
position ``Q_t = floor(initial_capital_rub / margin_t)`` recomputed per bar
from the fixed initial capital and that bar's margin, the threshold
``r_min = 100 / entry_volume_cap_percent`` (default 5.0 -> 20), and a
1-contract zero-volume floor for the log variant. ``r_min`` and ``Q_t`` are
derived only — never exposed as settings — and changing the entry-volume cap
also changes which sub-period is selected.
"""

from __future__ import annotations

import fcntl
import json
import math
import os
import threading
from collections.abc import Callable, Generator, Iterable, Mapping
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, fields
from decimal import Decimal
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any, cast

from moex_spread_lab.core.constants import (
    DEFAULT_ENTRY_VOLUME_CAP_PERCENT,
    DEFAULT_INITIAL_CAPITAL_RUB,
    DEFAULT_OPTUNA_STARTUP_TRIALS,
    DEFAULT_RANDOM_SEED,
    DEFAULT_SLIPPAGE_TICKS,
    DEFAULT_VALIDATION_PERCENT,
    MARGIN_RATE,
    MAX_ENTRY_VOLUME_CAP_PERCENT,
    MAX_OPTUNA_TRIALS,
    MAX_RANDOM_SEED,
    MAX_RESEARCH_CAPITAL_RUB,
    MAX_SLIPPAGE_TICKS,
    MAX_VALIDATION_PERCENT,
    MIN_ENTRY_VOLUME_CAP_PERCENT,
    MIN_RESEARCH_CAPITAL_RUB,
    TRIALS_PER_STRATEGY,
)
from moex_spread_lab.core.constants import (
    # Redundant aliases keep the historical settings export for downstream modules.
    MAX_QUANTITY as MAX_QUANTITY,
)
from moex_spread_lab.core.constants import (
    MIN_DAILY_VOLUME as MIN_DAILY_VOLUME,
)

from .margin import MARGIN_METHOD, margin_metadata
from .search_settings import (
    SEARCH_SETTING_KEYS,
    finite_number,
    freeze,
    parameter_bounds,
    startup_trials,
    thawed,
)
from .timeframes import DEFAULT_TIMEFRAME, TIMEFRAMES, get_timeframe
from .w0 import W0Error, load_object

DEFAULT_PRICE_FILL = "reference_same_bar"
VALID_PRICE_FILLS = ("next_open", "next_close", "reference_same_bar")
DEFAULT_LIQUIDITY_PERIOD = "full"
VALID_LIQUIDITY_PERIODS = ("full", "kadane_log", "kadane_discrete")
DEFAULT_LIQUIDITY_TIMEFRAME = "global"
VALID_LIQUIDITY_TIMEFRAMES = ("global", *(spec.id for spec in TIMEFRAMES))
# 0 means "draw a fresh seed for every run"; any other value makes every random
# choice of the project reproducible.


# Schema marker embedded in ResearchSettings.metadata() so stored run identities are
# self-describing when fields are added; older readers ignore unknown top-level keys.
RESEARCH_SETTINGS_SCHEMA = "research-settings.v4"


def validation_percent(value: object) -> float:
    if type(value) not in (int, float):
        raise W0Error("Доля проверки должна быть числом от 0 до 50%.")
    numeric = cast(int | float, value)
    if not 0 <= numeric <= MAX_VALIDATION_PERCENT or not math.isfinite(numeric):
        raise W0Error("Доля проверки должна быть числом от 0 до 50%.")
    return int(numeric) if int(numeric) == numeric else numeric


def random_seed(value: object) -> int:
    """A non-negative integer seed; 0 asks for a fresh random seed per run."""
    if type(value) is not int or not 0 <= value <= MAX_RANDOM_SEED:
        raise W0Error(
            f"Сид должен быть целым числом от 0 до {MAX_RANDOM_SEED}; 0 — новый сид при каждом запуске."
        )
    return value


def _validated_initial_capital(value: object) -> float:
    if type(value) not in (int, float):
        raise W0Error(
            "Капитал должен быть числом от 0,01 до 1 000 000 000 ₽, не более двух знаков после запятой."
        )
    numeric = cast(int | float, value)
    if (
        not MIN_RESEARCH_CAPITAL_RUB <= numeric <= MAX_RESEARCH_CAPITAL_RUB
        or not math.isfinite(numeric)
        or round(numeric, 2) != numeric
    ):
        raise W0Error(
            "Капитал должен быть числом от 0,01 до 1 000 000 000 ₽, не более двух знаков после запятой."
        )
    return float(numeric)


def _validated_slippage(value: object) -> float:
    if type(value) not in (int, float):
        raise W0Error("Проскальзывание должно быть числом от 0 до 10 тиков.")
    numeric = cast(int | float, value)
    if not 0 <= numeric <= MAX_SLIPPAGE_TICKS or not math.isfinite(numeric):
        raise W0Error("Проскальзывание должно быть числом от 0 до 10 тиков.")
    return float(numeric)


def entry_volume_cap_percent(value: object) -> float:
    """Share of the entry candle's reference volume a single entry may consume."""
    if type(value) not in (int, float) or not math.isfinite(cast(int | float, value)):
        raise W0Error("Лимит объёма входа должен быть числом от 0 до 100%.")
    numeric = float(cast(int | float, value))
    exact = Decimal(str(numeric))
    if (
        not MIN_ENTRY_VOLUME_CAP_PERCENT <= numeric <= MAX_ENTRY_VOLUME_CAP_PERCENT
        or exact.quantize(Decimal("0.01")) != exact
    ):
        raise W0Error("Лимит объёма входа должен быть числом от 0 до 100% с точностью 0,01%.")
    return numeric


def _validated_timeframe(value: object) -> str:
    try:
        return get_timeframe(value).id
    except ValueError as exc:
        raise W0Error(str(exc)) from exc


def _validated_price_fill(value: object) -> str:
    if not isinstance(value, str) or value not in VALID_PRICE_FILLS:
        raise W0Error(
            "Режим исполнения должен быть одним из: next_open, next_close, reference_same_bar."
        )
    return value


def _validated_liquidity_period(value: object) -> str:
    if not isinstance(value, str) or value not in VALID_LIQUIDITY_PERIODS:
        raise W0Error(
            "Период ликвидности должен быть одним из: " + ", ".join(VALID_LIQUIDITY_PERIODS) + "."
        )
    return value


def _validated_liquidity_timeframe(value: object) -> str:
    if not isinstance(value, str) or value not in VALID_LIQUIDITY_TIMEFRAMES:
        raise W0Error(
            "Таймфрейм ликвидности должен быть одним из: "
            + ", ".join(VALID_LIQUIDITY_TIMEFRAMES)
            + "."
        )
    return value


def _validated_margin_method(value: object) -> str:
    if value != MARGIN_METHOD:
        raise W0Error("Поддерживается только метод ГО «Константа 10%».")
    return MARGIN_METHOD


# One process-wide lock guards the read-modify-write cycle inside save_settings;
# a sidecar flock covers other processes (e.g. a second web worker). Readers need no
# lock: the temp-file + os.replace publish is atomic.
_SETTINGS_LOCK = threading.Lock()


@contextmanager
def _settings_file_lock(path: Path) -> Generator[None]:
    lock_path = path.with_name(path.name + ".lock")
    with lock_path.open("a", encoding="utf-8") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _validated_optuna_trials(value: object) -> int:
    if type(value) is not int or not 1 <= value <= MAX_OPTUNA_TRIALS:
        raise W0Error(f"Число испытаний поиска: целое от 1 до {MAX_OPTUNA_TRIALS} на стратегию.")
    return value


def _validated_search_starts(value: object) -> frozendict[str, Any]:
    if not isinstance(value, Mapping):
        raise W0Error("Начальные параметры поиска должны быть объектом по стратегиям.")
    result: dict[str, frozendict[str, Any]] = {}
    for strategy, params in cast(Mapping[object, Any], value).items():
        if not isinstance(strategy, str) or not isinstance(params, Mapping):
            raise W0Error("Некорректные начальные параметры поиска.")
        typed = cast(Mapping[str, Any], params)
        if not all(finite_number(v) for v in typed.values()):
            raise W0Error("Начальные параметры поиска должны быть конечными числами.")
        result[strategy] = freeze(typed)
    return freeze(result)


_VALIDATORS: dict[str, Callable[[object], object]] = {
    "validation_percent": validation_percent,
    "initial_capital_rub": _validated_initial_capital,
    "timeframe": _validated_timeframe,
    "liquidity_period": _validated_liquidity_period,
    "liquidity_timeframe": _validated_liquidity_timeframe,
    "price_fill": _validated_price_fill,
    "slippage_ticks": _validated_slippage,
    "entry_volume_cap_percent": entry_volume_cap_percent,
    "random_seed": random_seed,
    "margin_method": _validated_margin_method,
    "optuna_trials": _validated_optuna_trials,
    "search_start_parameters": _validated_search_starts,
    "optuna_startup_trials": startup_trials,
    "search_parameter_bounds": parameter_bounds,
}


@dataclass(frozen=True)
class ResearchSettings:
    """One immutable snapshot for all search members, probes and result-period replays."""

    validation_percent: float = DEFAULT_VALIDATION_PERCENT
    slippage_ticks: float = DEFAULT_SLIPPAGE_TICKS
    entry_volume_cap_percent: float = DEFAULT_ENTRY_VOLUME_CAP_PERCENT
    initial_capital_rub: float = DEFAULT_INITIAL_CAPITAL_RUB
    timeframe: str = DEFAULT_TIMEFRAME
    liquidity_period: str = DEFAULT_LIQUIDITY_PERIOD
    liquidity_timeframe: str = DEFAULT_LIQUIDITY_TIMEFRAME
    price_fill: str = DEFAULT_PRICE_FILL
    random_seed: int = DEFAULT_RANDOM_SEED
    margin_method: str = MARGIN_METHOD
    optuna_startup_trials: int = DEFAULT_OPTUNA_STARTUP_TRIALS
    # Nested search maps are validated into frozendicts, so a snapshot shared by
    # search members and worker processes cannot drift after construction.
    search_parameter_bounds: Mapping[str, Mapping[str, Mapping[str, Any]]] = field(
        default_factory=frozendict
    )
    optuna_trials: int = TRIALS_PER_STRATEGY
    search_start_parameters: Mapping[str, Mapping[str, Any]] = field(default_factory=frozendict)

    def __post_init__(self) -> None:
        for key, validator in _VALIDATORS.items():
            object.__setattr__(self, key, validator(getattr(self, key)))

    def metadata(self) -> dict[str, float | bool | str]:
        # Search-only configuration is recorded by search reports, not manual proofs.
        financial = {
            item.name: getattr(self, item.name)
            for item in fields(self)
            if item.name not in SEARCH_SETTING_KEYS
        }
        payload = {"schema": RESEARCH_SETTINGS_SCHEMA, **financial, **margin_metadata()}
        return cast(dict[str, float | bool | str], payload)

    @classmethod
    def load(cls, root: Path) -> ResearchSettings:
        return cls(**read_settings(root))


DEFAULT_RESEARCH_SETTINGS = ResearchSettings()


def _validated_patch(value: object, *, stored: bool = False) -> dict[str, object]:
    if not isinstance(value, dict):
        raise W0Error("Неизвестные или пустые настройки расчёта.")
    mapping = dict(cast(dict[str, object], value))
    rate = mapping.pop("margin_rate", MARGIN_RATE)
    if type(rate) not in (int, float) or rate != MARGIN_RATE:
        raise W0Error("Ставка ГО фиксирована: 10%.")
    schema = mapping.pop("schema", RESEARCH_SETTINGS_SCHEMA)
    if schema != RESEARCH_SETTINGS_SCHEMA and not (
        stored
        and schema in ("research-settings.v1", "research-settings.v2", "research-settings.v3")
    ):
        raise W0Error("Версия настроек расчёта не поддерживается.")
    if stored:
        # Read-only migration of retired v1 preferences; writes reject these unknown fields.
        mapping.pop("allow_failed_volume", None)
        mapping.pop("allow_failed_capital", None)
    if not mapping or mapping.keys() - _VALIDATORS.keys():
        raise W0Error("Неизвестные или пустые настройки расчёта.")
    return {key: _VALIDATORS[key](item) for key, item in mapping.items()}


def settings_with_override(
    root: Path, override: dict[str, object] | None = None
) -> ResearchSettings:
    """Build a validated in-memory snapshot without persisting research preferences."""
    settings = read_settings(root)
    if override:
        settings.update(_validated_patch(override))
    return ResearchSettings(**settings)


def settings_path(root: Path) -> Path:
    return root / "data/analytics/research-settings.json"


def read_settings(root: Path) -> dict[str, Any]:
    try:
        stored = _validated_patch(
            load_object(settings_path(root), label="research settings", error=W0Error),
            stored=True,
        )
        if "validation_percent" not in stored:
            raise W0Error("В настройках отсутствует доля проверки.")
        # Older files omit newer preferences. GET supplies defaults without rewriting them.
        # Roundtrip output stays constructor-shaped (no schema marker); metadata() adds it.
        return thawed(asdict(ResearchSettings(**cast(dict[str, Any], stored))))
    except FileNotFoundError:
        return thawed(asdict(ResearchSettings()))
    except (ValueError, UnicodeError) as exc:
        raise W0Error("Не удалось прочитать настройки расчёта. Сохраните их заново.") from exc


def save_settings(
    root: Path,
    body: object,
    validate: Callable[[ResearchSettings], None] | None = None,
) -> dict[str, Any]:
    """Merge, validate and atomically publish one settings update.

    The merged snapshot is built and checked by ``validate`` (semantic rules from
    higher layers, e.g. live strategy schemas) under the same locks as the write,
    so concurrent partial updates can never publish a combination neither request
    validated.
    """
    patch = _validated_patch(body)
    path = settings_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    with _SETTINGS_LOCK, _settings_file_lock(path):
        # A full valid submission can also repair corrupt settings. Legacy split-only
        # clients and partial updates must preserve every other saved preference.
        if patch.keys() == _VALIDATORS.keys():
            merged = patch
        else:
            try:
                current = read_settings(root)
            except W0Error:
                # A complete legacy v2 form can still repair corrupt storage;
                # partial writes may not erase unrelated settings.
                required = _VALIDATORS.keys() - SEARCH_SETTING_KEYS
                if not required <= patch.keys():
                    raise
                current = thawed(asdict(ResearchSettings()))
            merged = cast(dict[str, object], current | patch)
        candidate = ResearchSettings(**cast(dict[str, Any], merged))
        if validate is not None:
            validate(candidate)
        settings = cast(dict[str, Any], thawed(asdict(candidate)))
        # A sibling temporary file keeps replacement atomic for concurrent readers.
        with NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, delete=False
        ) as handle:
            temporary = Path(handle.name)
            try:
                handle.write(json.dumps(settings) + "\n")
                # Flush and fsync before replace, and the directory after it: without
                # the syncs a crash can leave an empty or missing settings file.
                handle.flush()
                os.fsync(handle.fileno())
                handle.close()
                os.replace(temporary, path)
                try:
                    dir_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
                except OSError:
                    dir_fd = None
                if dir_fd is not None:
                    try:
                        os.fsync(dir_fd)
                    finally:
                        os.close(dir_fd)
            finally:
                temporary.unlink(missing_ok=True)
    return settings


@dataclass(frozen=True)
class EvaluationSplit:
    percent: float
    training: tuple[str, ...]
    validation: tuple[str, ...]

    @classmethod
    def from_dates(cls, dates: Iterable[str], percent: float) -> EvaluationSplit:
        percent = validation_percent(percent)
        dates = tuple(dates)
        if not dates or (percent and len(dates) < 2):
            raise W0Error("Недостаточно наблюдений для выбранного разбиения.")
        if any(dates[index] >= dates[index + 1] for index in range(len(dates) - 1)):
            raise W0Error("Даты должны быть строго возрастающими и уникальными.")
        # Round down to complete observations, but never silently disable a requested check.
        count = max(1, int(len(dates) * Decimal(str(percent)) / 100)) if percent else 0
        cut = len(dates) - count
        return cls(percent, dates[:cut], dates[cut:])

    @property
    def basis(self) -> str:
        return "validation" if self.validation else "training"

    def metadata(self) -> dict[str, object]:
        total = len(self.training) + len(self.validation)
        effective = (len(self.validation) / total * 100) if total else 0.0
        return {
            "validation_percent": self.percent,
            "effective_validation_percent": effective,
            "result_basis": self.basis,
            "periods": {
                "training": [self.training[0], self.training[-1]],
                "validation": [self.validation[0], self.validation[-1]]
                if self.validation
                else None,
            },
            "observations": {
                "training": len(self.training),
                "validation": len(self.validation),
            },
        }
