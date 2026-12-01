"""Offline pair-screener catalog builder."""

from __future__ import annotations

import json
import math
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any, Protocol, cast

from moex_spread_lab.accounting.account_risk import (
    DEFAULT_STRESS_VM_BUFFER,
    DEFAULT_UNCERTAINTY_BUFFER,
)
from moex_spread_lab.core.margin import maximum_contracts_margin
from moex_spread_lab.core.settings import DEFAULT_INITIAL_CAPITAL_RUB, MIN_DAILY_VOLUME
from moex_spread_lab.core.timeframes import DEFAULT_TIMEFRAME, TimeframeSpec, get_timeframe
from moex_spread_lab.core.w0 import W0Error, validate_contract_terms
from moex_spread_lab.data import universe as _catalog
from moex_spread_lab.data.lake.bar_types import DataLakeError
from moex_spread_lab.data.lake.inputs_manifest import read_inputs_manifest
from moex_spread_lab.strategies.registry import builtin_pair_strategies

from ..funding_carry.study import fetch_history
from ..mart_sources import active_mart, mart_instruments
from ..pair_data import daily_volumes, leg_volumes, positive_leg_days
from .inputs import BarSeries, CandleSummary, ScreenerInputs, _candle_summary, _make_proof_funding

# Typed aliases of the core research registry: same objects, precise static types.
HISTORY_WINDOWS: dict[str, tuple[str, str]] = _catalog.HISTORY_WINDOWS
PAIRS: tuple[dict[str, str], ...] = _catalog.PAIRS


def _builtin_strategies_payload() -> dict[str, dict[str, Any]]:
    return {
        pid: {
            "label": plugin.label_ru,
            "parameters": {spec.name: spec.default for spec in plugin.parameter_schema()},
        }
        for pid, plugin in builtin_pair_strategies().items()
    }


STRATEGIES: dict[str, dict[str, Any]] = _builtin_strategies_payload()

InstrumentRow = dict[str, Any]
Instruments = dict[str, InstrumentRow]
PairEntry = dict[str, Any]
FileSet = tuple[Path, ...]


class FundingStatuses(Protocol):
    """The narrow funding-evidence surface the catalog needs."""

    def statuses(
        self,
        pair: Mapping[str, str],
        positive_days: set[str],
        price_files: Sequence[Path],
        funding_files: Sequence[Path],
        *,
        through: str | None = None,
    ) -> tuple[dict[str, bool], dict[str, str]]: ...


def _instrument_rows(payload: object) -> Iterable[InstrumentRow]:
    """Yield well-formed instrument rows from an already parsed intake document."""
    if not isinstance(payload, dict):
        return
    source = cast(dict[str, Any], payload)
    rows = source.get("instruments")
    if not isinstance(rows, list):
        return
    for row in cast(list[Any], rows):
        if isinstance(row, dict) and cast(dict[str, Any], row).get("secid"):
            yield cast(dict[str, Any], row)


def _read_instruments(path: Path) -> Instruments:
    """Read one intake document; an unreadable, malformed or rowless file yields no rows."""
    try:
        payload: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {cast(str, row["secid"]): row for row in _instrument_rows(payload)}


def _load_instruments(inputs: ScreenerInputs) -> Instruments:
    """Current intake first, then historical terms layered on top (unknown keys kept)."""
    mart_inst = mart_instruments(inputs.root)
    if mart_inst is not None:
        return mart_inst
    instruments = _read_instruments(inputs.root / "data/w1/historical-contracts.json")
    instruments.update(_read_instruments(inputs.contracts))
    return instruments


def _bar_within_through(begin: Any, through: str) -> bool:
    stamp = str(begin)
    if len(through) == 10:
        return stamp[:10] <= through
    return stamp[:19].replace(" ", "T") <= through[:19].replace(" ", "T")


def _leg_summary_through(series: BarSeries, through: str | None) -> CandleSummary:
    if through is None:
        return _candle_summary(series)
    rows = [
        row
        for row in series.rows
        if row.get("begin") and _bar_within_through(row["begin"], through)
    ]
    timestamps = {str(row["begin"]) for row in rows if row.get("close") is not None}
    closes = {
        str(row["begin"]).replace(" ", "T"): row.get("close")
        for row in rows
        if row.get("begin") and row.get("close") is not None
    }
    return CandleSummary(
        timestamps=frozenset(timestamps), volumes=daily_volumes(rows), closes=closes
    )


def _pair_bar_stats(
    inputs: ScreenerInputs,
    pair_id: str,
    near: str,
    far: str,
    timeframe: str,
    through: str | None = None,
) -> tuple[str | None, str | None, int, set[str], dict[str, float] | None]:
    try:
        near_sum = _leg_summary_through(
            inputs.bars(pair_id, near, timeframe, columns=("begin", "close", "volume")),
            through,
        )
        far_sum = _leg_summary_through(
            inputs.bars(pair_id, far, timeframe, columns=("begin", "close", "volume")),
            through,
        )
    except (W0Error, DataLakeError):
        return None, None, 0, set(), None
    common_ts = near_sum["timestamps"] & far_sum["timestamps"]
    history_from, history_to, obs = (
        (min(common_ts)[:10], max(common_ts)[:10], len(common_ts)) if common_ts else (None, None, 0)
    )
    pos_days = positive_leg_days(near_sum["volumes"], far_sum["volumes"])
    best = leg_volumes(near_sum["volumes"], far_sum["volumes"])
    return (
        history_from,
        history_to,
        obs,
        pos_days,
        (None if best is None else {near: best["near"], far: best["far"]}),
    )


def _resolve_proof_availability(
    inputs: ScreenerInputs,
    pair: dict[str, str],
    spec: TimeframeSpec,
    funding: FundingStatuses,
    stats: tuple[set[str], int, str | None],
    file_sets: tuple[FileSet, FileSet],
) -> tuple[dict[str, bool], dict[str, str]]:
    pos_days, obs, through = stats
    price_files, funding_files = file_sets
    days: set[str] = (
        pos_days
        if pair["family"] == "perpetual_quarterly_same_asset" and spec.supports_funding_strategy
        else set()
    )
    proof_available: dict[str, bool]
    reasons: dict[str, str]
    if spec.supports_funding_strategy:
        proof_available, reasons = (
            funding.statuses(pair, days, price_files, funding_files)
            if through is None
            else funding.statuses(pair, days, price_files, funding_files, through=through)
        )
    else:
        missing_price = next(
            (p for p in price_files if not inputs.bar_store.source_available(p)), None
        )
        proof_available = {
            "mean_reversion": missing_price is None and obs >= 2,
            "funding_only": False,
        }
        reasons = {}
        if missing_price is not None:
            reasons["mean_reversion"] = (
                f"{spec.label}: нет локальных данных для выбранного интервала."
            )
        elif obs < 2:
            reasons["mean_reversion"] = "Меньше двух общих ценовых наблюдений."
    if not spec.supports_pair_proof:
        proof_available["mean_reversion"] = False
        reasons["mean_reversion"] = (
            f"{spec.label}: ценовой pair-proof не реализован для этого интервала."
        )
    if not spec.supports_funding_strategy:
        proof_available["funding_only"] = False
        reasons["funding_only"] = f"{spec.label}: carry требует дневных расчётных ставок."
    return proof_available, reasons


def _valid_positive_float(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    f = float(value)
    return f if math.isfinite(f) and f > 0 else None


def _pair_margin_metrics(
    margin: float | None, initial_capital: float
) -> tuple[float | None, float | None, bool | None]:
    cap = _valid_positive_float(initial_capital)
    if margin is None or cap is None:
        return None, None, None
    return (
        round(margin / cap * 100, 2),
        margin,
        3 * margin + DEFAULT_STRESS_VM_BUFFER + DEFAULT_UNCERTAINTY_BUFFER <= cap,
    )


def _window_margin(
    inputs: ScreenerInputs,
    pair: dict[str, str],
    timeframe: str,
    instruments: Instruments,
    through: str | None,
) -> float | None:
    start, end = HISTORY_WINDOWS[pair["pair_id"]]
    try:
        marks: list[dict[str, Any]] = []
        for secid in (pair["near"], pair["far"]):
            summary = _leg_summary_through(
                inputs.bars(
                    pair["pair_id"], secid, timeframe, columns=("begin", "close", "volume")
                ),
                through,
            )
            marks.append(
                {ts: close for ts, close in summary["closes"].items() if start <= ts[:10] <= end}
            )
        common = marks[0].keys() & marks[1].keys()
        return maximum_contracts_margin(
            instruments.get(pair["near"], {}),
            instruments.get(pair["far"], {}),
            ((marks[0][t], marks[1][t]) for t in sorted(common)),
        )
    except (W0Error, DataLakeError):
        return None


def _relative_paths(root: Path, paths: Sequence[Path]) -> list[str]:
    return [str(p.relative_to(root)) if p.is_relative_to(root) else str(p) for p in paths]


def _diagnostic_code(
    spec: TimeframeSpec,
    missing_paths: Sequence[Path],
    tradable: bool,
    has_volumes: bool,
    obs: int,
) -> str:
    if has_volumes and not tradable:
        return "thin_leg"
    if not spec.supports_pair_proof and not spec.supports_funding_strategy:
        return "intraday_not_supported"
    if missing_paths:
        return "h1_outside_known_paths" if spec.id == "1h" else "no_local_file"
    if obs < 2:
        return "few_observations"
    return "unknown"


def _build_data_diagnostics(
    inputs: ScreenerInputs,
    pair: dict[str, str],
    spec: TimeframeSpec,
    price_files: FileSet,
    available: dict[str, bool],
    stats: tuple[str | None, str | None, int, bool, bool],
    through: str | None,
) -> dict[str, Any] | None:
    if any(available.values()):
        return None
    h_from, h_to, obs, tradable, has_volumes = stats
    missing_paths = [p for p in price_files if not inputs.bar_store.source_available(p)]
    secid = (
        pair["far"] if len(price_files) > 1 and price_files[1] in missing_paths else pair["near"]
    )
    code = _diagnostic_code(spec, missing_paths, tradable, has_volumes, obs)
    cached_from, cached_till = h_from, h_to
    if spec.id != "1d" and cached_till is None:
        d_from, d_to, _, _, _ = _pair_bar_stats(
            inputs, pair["pair_id"], pair["near"], pair["far"], "1d", through=through
        )
        cached_from, cached_till = d_from, d_to
    action = (
        "relax_volume"
        if code == "thin_leg"
        else "switch_to_1d"
        if spec.id != "1d" and cached_till is not None
        else "run_intake"
    )
    return {
        "code": code,
        "secid": secid,
        "timeframe": spec.id,
        "expected_paths": _relative_paths(inputs.root, missing_paths or price_files[:2]),
        "found_at": None,
        "cached_from": cached_from,
        "cached_till": cached_till,
        "action": action,
    }


def _manifest_unavailable_entry(
    pair: dict[str, str],
    spec: TimeframeSpec,
    instruments: Instruments,
    initial_capital: float,
    manifest_entry: dict[str, Any],
) -> PairEntry:
    pair_id, near, far = pair["pair_id"], pair["near"], pair["far"]
    absent_terms: InstrumentRow = {}
    margin_pct, margin, passes_cap = _pair_margin_metrics(None, initial_capital)
    raw_code = str(manifest_entry.get("reason_code") or "no_local_file")
    code = "no_local_file" if raw_code == "not_applicable" else raw_code
    reason = f"{spec.label}: нет локальных данных для выбранного интервала."
    return {
        "id": pair_id,
        "timeframe": spec.id,
        "near": near,
        "far": far,
        "family": pair["family"],
        "from": manifest_entry.get("from"),
        "to": manifest_entry.get("till"),
        "observations": int(manifest_entry.get("rows") or 0),
        "expiry": manifest_entry.get("expiry") or instruments.get(far, absent_terms).get("expiry"),
        "current_margin_pct": margin_pct,
        "max_pair_margin_rub": margin,
        "passes_capital_screen": passes_cap,
        "tradable_every_day": None,
        "min_daily_volume_rule": MIN_DAILY_VOLUME,
        "min_leg_daily_volume": None,
        "strategies": {"mean_reversion": False, "funding_only": False},
        "proof_strategies": {"mean_reversion": False, "funding_only": False},
        "data_reasons": {"mean_reversion": reason, "funding_only": reason},
        "data_diagnostics": {
            "code": code,
            "secid": near,
            "timeframe": spec.id,
            "expected_paths": [],
            "found_at": None,
            "cached_from": None,
            "cached_till": None,
            "action": "run_intake",
        },
        "status": "intake_required",
    }


def _catalog_pair_entry(
    inputs: ScreenerInputs,
    pair: dict[str, str],
    spec: TimeframeSpec,
    funding: FundingStatuses,
    instruments: Instruments,
    initial_capital: float,
    through: str | None = None,
) -> PairEntry:
    timeframe = spec.id
    pair_id, near, far = pair["pair_id"], pair["near"], pair["far"]
    h_from, h_to, obs, pos_days, volumes = _pair_bar_stats(
        inputs, pair_id, near, far, timeframe, through=through
    )
    try:
        price_files = (
            inputs.candles(pair_id, near, timeframe),
            inputs.candles(pair_id, far, timeframe),
            inputs.benchmark,
            inputs.contracts,
        )
    except DataLakeError:
        price_files = (
            inputs.root / "data/w1/candles" / f"{near}_{spec.file_suffix}.json",
            inputs.root / "data/w1/candles" / f"{far}_{spec.file_suffix}.json",
            inputs.benchmark,
            inputs.contracts,
        )
    start, end = HISTORY_WINDOWS[pair_id]
    funding_files = (
        inputs.history_cache(pair_id) / f"{near}-{start}-{end}-0.json",
        inputs.history_cache(pair_id) / f"{far}-{start}-{end}-0.json",
        inputs.benchmark,
        inputs.contracts,
    )
    tradable = volumes is not None and min(volumes.values()) >= MIN_DAILY_VOLUME
    proof_available, reasons = _resolve_proof_availability(
        inputs, pair, spec, funding, (pos_days, obs, through), (price_files, funding_files)
    )
    available = {
        "mean_reversion": tradable and proof_available["mean_reversion"],
        "funding_only": tradable and proof_available["funding_only"],
    }
    absent_terms: InstrumentRow = {}
    margin_pct, margin, passes_cap = _pair_margin_metrics(
        _window_margin(inputs, pair, timeframe, instruments, through), initial_capital
    )
    status = (
        "excluded_thin_leg"
        if volumes is not None and not tradable
        else "local_inputs_available"
        if any(available.values())
        else "proof_ready_thin_leg"
        if any(proof_available.values())
        else "intake_required"
    )
    diagnostics = _build_data_diagnostics(
        inputs,
        pair,
        spec,
        price_files,
        available,
        (h_from, h_to, obs, tradable, volumes is not None),
        through,
    )
    entry: PairEntry = {
        "id": pair_id,
        "timeframe": timeframe,
        "near": near,
        "far": far,
        "family": pair["family"],
        "from": h_from,
        "to": h_to,
        "observations": obs,
        "expiry": instruments.get(far, absent_terms).get("expiry"),
        "current_margin_pct": margin_pct,
        "max_pair_margin_rub": margin,
        "passes_capital_screen": passes_cap,
        "tradable_every_day": tradable if volumes is not None else None,
        "min_daily_volume_rule": MIN_DAILY_VOLUME,
        "min_leg_daily_volume": min(volumes.values()) if volumes else None,
        "strategies": available,
        "proof_strategies": proof_available,
        "data_reasons": reasons,
        "data_diagnostics": diagnostics,
        "status": status,
    }
    return entry


def _gate_contract_terms(entry: PairEntry, instruments: Instruments) -> None:
    if entry["observations"] < 2:
        return
    for secid in (entry["near"], entry["far"]):
        try:
            validate_contract_terms(secid, instruments.get(secid))
        except W0Error:
            reason = f"Неполная спецификация контракта {secid}: нужны проверенные параметры лота, шага цены и ГО."
            entry.update(
                status="intake_required",
                strategies={"mean_reversion": False, "funding_only": False},
                proof_strategies={"mean_reversion": False, "funding_only": False},
                data_reasons={"mean_reversion": reason, "funding_only": reason},
                data_diagnostics={
                    "code": "contract_terms_missing",
                    "secid": secid,
                    "timeframe": entry["timeframe"],
                    "action": "run_intake",
                },
            )
            return


def catalog(
    inputs: ScreenerInputs,
    *,
    registry: Sequence[dict[str, str]] = PAIRS,
    funding: FundingStatuses | None = None,
    initial_capital: float = DEFAULT_INITIAL_CAPITAL_RUB,
    timeframe: str = DEFAULT_TIMEFRAME,
    fetch_fn: Callable[..., dict[str, Any]] = fetch_history,
    through: str | None = None,
) -> dict[str, Any]:
    spec = get_timeframe(timeframe)
    resolved_funding = funding or _make_proof_funding(inputs, fetch_fn=fetch_fn)
    instruments = _load_instruments(inputs)
    manifest = read_inputs_manifest(inputs.root)
    manifest_pairs = cast(dict[str, Any], manifest.get("pairs", {})) if manifest else {}
    pairs: list[PairEntry] = []
    for pair in registry:
        m_entry = cast(
            dict[str, Any] | None,
            cast(dict[str, Any], manifest_pairs.get(pair["pair_id"], {})).get(timeframe),
        )
        if m_entry is not None and m_entry.get("status") != "complete":
            pairs.append(
                _manifest_unavailable_entry(pair, spec, instruments, initial_capital, m_entry)
            )
        else:
            pairs.append(
                _catalog_pair_entry(
                    inputs,
                    pair,
                    spec,
                    resolved_funding,
                    instruments,
                    initial_capital,
                    through=through,
                )
            )
    for entry in pairs:
        _gate_contract_terms(entry, instruments)
    mart = active_mart(inputs.root)
    manifest_sha = (
        manifest.get("manifest_sha256")
        if manifest
        else (mart.manifest.get("inputs_manifest_sha256") if mart is not None else None)
    )
    return {
        "timeframe": timeframe,
        "pairs": pairs,
        "strategies": STRATEGIES,
        "execution_defaults": {"slippage_ticks": 1.0, "quantity": 1},
        "min_daily_volume": MIN_DAILY_VOLUME,
        "manifest_sha256": manifest_sha,
        "price_warning": "Исторические candle/расчётные значения — аналитические ценовые прокси, не исполнения.",
    }
