"""Pair-screener runner validation and deterministic ``build_result`` outcomes.

Covers runtime type guards for ``selection`` and ``parameters``, parameter/execution range
validation, and stable run ids across mean-reversion and funding-only branches.
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest

from moex_spread_lab.core.derived_cache import HashedJSONCache
from moex_spread_lab.core.settings import save_settings
from moex_spread_lab.core.universe import MAX_QUANTITY
from moex_spread_lab.data import HISTORY_FIELDS, history_url
from moex_spread_lab.data.universe import PAIRS
from moex_spread_lab.strategies.pair_screener import inputs as inputs_module
from moex_spread_lab.strategies.pair_screener import normalization as normalization_module
from moex_spread_lab.strategies.pair_screener.inputs import (
    HISTORY_WINDOWS,
    ScreenerError,
    ScreenerInputs,
)
from moex_spread_lab.strategies.pair_screener.runner import (
    _parameters,
    build_result,
    execution_settings,
)
from strategy_fixtures import write_lqdt_lineage, write_near_far_contracts


def _write_fixture(root: Path) -> list[date]:
    inputs = ScreenerInputs(root)
    inputs.contracts.parent.mkdir(parents=True, exist_ok=True)
    instruments = [
        {
            "secid": secid,
            "stable_id": secid,
            "board": "RFUD",
            "expiry": "2026-12-17",
            "lot_size": 1000,
            "tick_size": 0.001,
            "tick_value": 1,
            "initial_margin": 1000,
            "source_vintage": "current_snapshot",
        }
        for secid in ("CNYRUBF", "CRZ6", "GLDRUBF", "GLZ6")
    ]
    inputs.contracts.write_text(
        json.dumps({"schema_version": "iss-intake.v1", "instruments": instruments}),
        encoding="utf-8",
    )
    inputs.benchmark.parent.mkdir(parents=True, exist_ok=True)
    days: list[date] = []
    current = date(2026, 3, 23)
    while len(days) < 50:
        if current.weekday() < 5:
            days.append(current)
        current += timedelta(days=1)
    inputs.benchmark.write_text(
        json.dumps(
            {
                "schema_version": "lqdt-lineage.v1",
                "rows": [
                    {
                        "date": day.isoformat(),
                        "price": 1 + index * 0.0003,
                        "source_kind": "observed",
                        "source_ticker": "LQDT",
                    }
                    for index, day in enumerate(days)
                ],
            }
        ),
        encoding="utf-8",
    )
    for pair_id in ("CNYRUBF/CRZ6", "GLDRUBF/GLZ6"):
        near, far = pair_id.split("/")
        start, end = HISTORY_WINDOWS[pair_id]
        for secid, offset in ((near, 0), (far, 1)):
            candle_path = inputs.candles(pair_id, secid)
            candle_path.parent.mkdir(parents=True, exist_ok=True)
            candle_path.write_text(
                json.dumps(
                    {
                        "schema_version": "iss-candles.v1",
                        "secid": secid,
                        "interval": 24,
                        "rows": [
                            {
                                "begin": f"{day.isoformat()} 00:00:00",
                                "open": 10 + offset + i * 0.01 + (i % 8) * 0.003 - 0.002,
                                "close": 10 + offset + i * 0.01 + (i % 8) * 0.003,
                                "volume": 500,
                                "price_proxy_kind": "candle_close",
                            }
                            for i, day in enumerate(days)
                        ],
                    }
                ),
                encoding="utf-8",
            )
            cache_path = inputs.history_cache(pair_id) / f"{secid}-{start}-{end}-0.json"
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            history_rows = [
                [
                    "RFUD",
                    day.isoformat(),
                    secid,
                    10 + offset + i * 0.01,
                    10 + offset + (i - 1) * 0.01 if i > 0 else 10 + offset,
                    0.015 if secid == near else None,
                    1000,
                    10000.0,
                    500,
                    10 + offset + i * 0.01,
                    1,
                    None,
                ]
                for i, day in enumerate(days)
            ]
            cached_payload = {
                "history": {"columns": list(HISTORY_FIELDS), "data": history_rows},
                "history.cursor": {
                    "columns": ["INDEX", "TOTAL", "PAGESIZE"],
                    "data": [[0, len(history_rows), 100]],
                },
            }
            cache_path.write_text(
                json.dumps(
                    {
                        "url": history_url(secid, start, end, 0, HISTORY_FIELDS),
                        "payload": cached_payload,
                        "cached_at": datetime.now(UTC).isoformat(),
                        "raw_response_sha256": ("cd" if secid == near else "ef") * 32,
                    }
                ),
                encoding="utf-8",
            )
    return days


def test_parameters_validation_and_runtime_guards() -> None:
    assert _parameters({}, "mean_reversion") == {"lookback": 20, "entry_z": 2.0, "exit_z": 0.5}
    assert _parameters({"parameters": {"lookback": 10}}, "funding_only") == {"lookback": 10}
    for bad_params in (cast(Any, ["not-a-dict"]), cast(Any, "bad"), {"unknown": 1}):
        with pytest.raises(ScreenerError, match="неизвестный параметр"):
            _parameters({"parameters": bad_params}, "mean_reversion")
    for bad_lookback in (True, 4, 81, 10.5):
        with pytest.raises(ScreenerError, match="lookback"):
            _parameters({"parameters": {"lookback": bad_lookback}}, "mean_reversion")
    for bad_num in (False, float("nan"), float("inf"), "2.0"):
        with pytest.raises(ScreenerError, match="entry_z"):
            _parameters({"parameters": {"entry_z": bad_num}}, "mean_reversion")
    for params, field in (
        ({"entry_z": 0.4}, "entry_z"),
        ({"entry_z": 5.1}, "entry_z"),
        ({"exit_z": -0.1}, "exit_z"),
        ({"entry_z": 2.05}, "entry_z"),
        ({"entry_z": 5.0, "exit_z": 4.5}, "exit_z"),
    ):
        with pytest.raises(ScreenerError, match=field):
            _parameters({"parameters": params}, "mean_reversion")
    with pytest.raises(ScreenerError, match="Порог выхода"):
        _parameters({"parameters": {"entry_z": 1.5, "exit_z": 1.5}}, "mean_reversion")


def test_execution_settings_validation() -> None:
    assert execution_settings({}) == {"slippage_ticks": 1.0, "quantity": 1}
    assert execution_settings({"slippage_ticks": 0, "quantity": 3}) == {
        "slippage_ticks": 0.0,
        "quantity": 3,
    }
    for bad_slip in (True, -0.1, 10.1, "1"):
        with pytest.raises(ScreenerError, match="slippage"):
            execution_settings({"slippage_ticks": bad_slip})
    for bad_qty in (False, 0, MAX_QUANTITY + 1, 1.5):
        with pytest.raises(ScreenerError, match="контрактов"):
            execution_settings({"quantity": bad_qty})


def test_build_result_rejects_invalid_selection_and_intraday_carry(tmp_path: Path) -> None:
    _write_fixture(tmp_path)
    inputs = ScreenerInputs(tmp_path)
    with pytest.raises(ScreenerError, match="выбор должен быть объектом"):
        build_result(inputs, cast(Any, ["not-a-mapping"]))
    with pytest.raises(ScreenerError, match="неизвестная стратегия"):
        build_result(inputs, {"pair": "CNYRUBF/CRZ6", "strategy": "unknown"})
    save_settings(tmp_path, {"timeframe": "1h"})
    with pytest.raises(ScreenerError, match="carry требует дневных"):
        build_result(inputs, {"pair": "CNYRUBF/CRZ6", "strategy": "funding_only"})


def test_build_result_branches_preserve_deterministic_run_ids(tmp_path: Path) -> None:
    days = _write_fixture(tmp_path)
    inputs = ScreenerInputs(tmp_path)

    mr = build_result(
        inputs,
        {"pair": "CNYRUBF/CRZ6", "strategy": "mean_reversion", "slippage_ticks": 1.0},
    )
    assert (
        mr["run_id"] == "9673f70fd1be975a"
    )  # re-recorded for #423 (explicit history-support policy in provenance)
    assert mr["metrics_scope"] == "full_history"

    mr_through = build_result(
        inputs,
        {
            "pair": "GLDRUBF/GLZ6",
            "strategy": "mean_reversion",
            "parameters": {"lookback": 15, "entry_z": 1.5, "exit_z": 0.4},
            "quantity": 2,
        },
        through=days[30].isoformat(),
    )
    assert mr_through["run_id"] == "64ba32b9f983f9fc"
    assert "evaluation" not in mr_through

    carry_cny = build_result(
        inputs,
        {
            "pair": "CNYRUBF/CRZ6",
            "strategy": "funding_only",
            "parameters": {"lookback": 10},
            "slippage_ticks": 0.5,
        },
        validation_share=20.0,
    )
    assert carry_cny["run_id"] == "b8118ac6cf850193"  # #508: overlap-capable carry journal
    assert all("Non-CNY" not in note for note in carry_cny["notes"])

    carry_gld = build_result(
        inputs,
        {"pair": "GLDRUBF/GLZ6", "strategy": "funding_only", "parameters": {"lookback": 10}},
    )
    assert carry_gld["run_id"] == "70fcdfd3a8490774"  # #508: overlap-capable carry journal
    assert any("Non-CNY funding-rule caps" in note for note in carry_gld["notes"])


def test_pair_screener_uses_bounded_caches_and_curated_exports():
    assert isinstance(inputs_module._CANDLE_SUMMARY_CACHE, HashedJSONCache)
    assert isinstance(normalization_module._NORMALIZED_BY_TS_CACHE, HashedJSONCache)
    assert not {"annotations", "Any", "dataclass", "math"} & set(inputs_module.__all__)
    assert not {"annotations", "Any", "bisect_left", "partial"} & set(normalization_module.__all__)
    assert not hasattr(ScreenerInputs, "screen_history")
    assert not hasattr(ScreenerInputs, "search_history")


def test_build_result_honors_initial_capital_across_branches_and_stress(tmp_path: Path) -> None:
    _write_fixture(tmp_path)
    save_settings(tmp_path, {"initial_capital_rub": 100000.0})
    inputs = ScreenerInputs(tmp_path)

    # quantity=4 fails VTB stress at 30k RUB, but passes at 100k RUB.
    mr = build_result(
        inputs,
        {"pair": "CNYRUBF/CRZ6", "strategy": "mean_reversion", "quantity": 4},
    )
    assert mr["daily"][0]["V"] == pytest.approx(100000.0)
    assert mr["daily"][0]["B"] == pytest.approx(100000.0)
    assert mr["metrics"]["lqdt_return_pct"] == pytest.approx(
        round((mr["daily"][-1]["B"] / 100000.0 - 1) * 100, 3)
    )
    assert mr["metrics"]["lqdt_return_pct"] > 0

    carry = build_result(
        inputs,
        {
            "pair": "CNYRUBF/CRZ6",
            "strategy": "funding_only",
            "parameters": {"lookback": 10},
            "quantity": 4,
        },
    )
    assert carry["daily"][0]["B"] == pytest.approx(100000.0)
    assert carry["metrics"]["lqdt_return_pct"] == pytest.approx(
        round((carry["daily"][-1]["B"] / 100000.0 - 1) * 100, 3)
    )
    assert carry["metrics"]["lqdt_return_pct"] > 0


@pytest.mark.parametrize("strategy", ["mean_reversion", "funding_only"])
def test_retired_stress_screen_does_not_block_an_affordable_run(
    tmp_path: Path, strategy: str
) -> None:
    _write_fixture(tmp_path)
    save_settings(tmp_path, {"initial_capital_rub": 30000.0})
    result = build_result(
        ScreenerInputs(tmp_path),
        {
            "pair": "CNYRUBF/CRZ6",
            "strategy": strategy,
            "parameters": {"lookback": 10} if strategy == "funding_only" else {},
            "quantity": 4,
        },
    )
    assert result["daily"][0]["B"] == pytest.approx(30000.0)
    assert "stress_remaining_capital_rub" not in result["metrics"]
    assert "current_pair_margin_rub" not in result["metrics"]
    if strategy == "funding_only":
        assert result["metrics"]["closed_trades"] + result["metrics"]["open_positions"] > 0


def test_build_result_through_ignores_post_cutoff_thin_volume_and_funding_gaps(
    tmp_path: Path,
) -> None:
    days = _write_fixture(tmp_path)
    cutoff = days[30].isoformat()
    late_day = days[-1].isoformat()

    # Inject post-through thin volume (a few contracts per bar) on CNYRUBF and GLDRUBF candles.
    for secid in ("CNYRUBF", "GLDRUBF"):
        candle_path = tmp_path / "data/w1/candles" / f"{secid}_1d.json"
        doc = json.loads(candle_path.read_text(encoding="utf-8"))
        for row in doc["rows"]:
            if str(row["begin"])[:10] == late_day:
                row["volume"] = 5
        candle_path.write_text(json.dumps(doc), encoding="utf-8")

    # Also drop post-through SWAPRATE on CNYRUBF across 4 trailing sessions (> MAX_GAP).
    start, end = HISTORY_WINDOWS["CNYRUBF/CRZ6"]
    hist_path = tmp_path / "data/carry-history-cache" / f"CNYRUBF-{start}-{end}-0.json"
    hist_doc = json.loads(hist_path.read_text(encoding="utf-8"))
    block = hist_doc["payload"]["history"]
    date_idx = block["columns"].index("TRADEDATE")
    swap_idx = block["columns"].index("SWAPRATE")
    trailing = {d.isoformat() for d in days[-4:]}
    for row in block["data"]:
        if row[date_idx] in trailing:
            row[swap_idx] = None
    hist_path.write_text(json.dumps(hist_doc), encoding="utf-8")

    inputs = ScreenerInputs(tmp_path)
    # Full-span run fails closed because of post-cutoff thin volume / funding gap:
    with pytest.raises(ScreenerError):
        build_result(inputs, {"pair": "CNYRUBF/CRZ6", "strategy": "mean_reversion"})
    # Causal slice up to cutoff succeeds without leaking post-cutoff issues:
    res = build_result(
        inputs,
        {
            "pair": "CNYRUBF/CRZ6",
            "strategy": "mean_reversion",
            "parameters": {"lookback": 10, "entry_z": 1.5, "exit_z": 0.5},
        },
        through=cutoff,
    )
    assert res["daily"][-1]["date"] <= cutoff


def test_mean_reversion_screener_keeps_zero_volume_signal_history_and_requires_open_quotes(
    tmp_path: Path,
) -> None:
    for sub in ("data/w1/candles", "data/benchmark"):
        (tmp_path / sub).mkdir(parents=True, exist_ok=True)
    save_settings(
        tmp_path,
        {
            "timeframe": "1h",
            "initial_capital_rub": 30000.0,
            "validation_percent": 0,
        },
    )
    pair = next(p for p in PAIRS if p["family"] != "perpetual_quarterly_same_asset")
    write_near_far_contracts(
        tmp_path / "data/w1/current-intake.json",
        near={
            "secid": pair["near"],
            "lot_size": 1,
            "tick_size": 1.0,
            "tick_value": 1.0,
            "initial_margin": 3000.0,
            "settlement": 3000.0,
            "expiry": "2026-06-18",
            "tariff_group": "index",
        },
        far={
            "secid": pair["far"],
            "lot_size": 1,
            "tick_size": 1.0,
            "tick_value": 1.0,
            "initial_margin": 3000.0,
            "settlement": 3000.0,
            "expiry": "2026-09-17",
            "tariff_group": "index",
        },
    )
    write_lqdt_lineage(
        tmp_path / "data/benchmark/lqdt-lineage.json",
        {"2026-02-01": 1.0, "2026-02-02": 1.001, "2026-02-03": 1.002},
    )
    bars = [
        ("2026-02-02 10:00:00", 3000.0, 3000.0, 100),
        ("2026-02-02 11:00:00", 3002.0, 3002.0, 100),
        ("2026-02-02 12:00:00", 2998.0, 2998.0, 100),
        ("2026-02-02 13:00:00", 3001.0, 3001.0, 100),
        ("2026-02-02 14:00:00", 2999.0, 2999.0, 100),
        ("2026-02-02 15:00:00", 3050.0, 3050.0, 100),
        ("2026-02-03 10:00:00", None, 3050.0, 0),
        ("2026-02-03 11:00:00", 3000.0, 3000.0, 200),
        ("2026-02-03 12:00:00", None, 3050.0, 200),
        ("2026-02-03 13:00:00", 3000.0, 3000.0, 200),
    ]
    (tmp_path / f"data/w1/candles/{pair['near']}_1h.json").write_text(
        json.dumps(
            {
                "schema_version": "iss-candles.v1",
                "secid": pair["near"],
                "interval": 60,
                "rows": [
                    {"begin": ts, "open": op, "close": cl, "volume": vol}
                    for ts, op, cl, vol in bars
                ],
            }
        )
    )
    (tmp_path / f"data/w1/candles/{pair['far']}_1h.json").write_text(
        json.dumps(
            {
                "schema_version": "iss-candles.v1",
                "secid": pair["far"],
                "interval": 60,
                "rows": [
                    {"begin": ts, "open": 3000.0, "close": 3000.0, "volume": 200}
                    for ts, _, _, _ in bars
                ],
            }
        )
    )
    inputs = ScreenerInputs(tmp_path)
    norm = normalization_module._normalized_series(
        inputs.bar_store.read(tmp_path / f"data/w1/candles/{pair['near']}_1h.json"),
        inputs.bar_store.read(tmp_path / f"data/w1/candles/{pair['far']}_1h.json"),
        tmp_path / "data/benchmark/lqdt-lineage.json",
        tmp_path / "data/w1/current-intake.json",
        near=pair["near"],
        far=pair["far"],
        timeframe="1h",
    )
    assert norm["rows"][6]["near_open"] is None
    assert norm["rows"][8]["near_open"] is None
    res = build_result(
        inputs,
        {
            "pair": pair["pair_id"],
            "strategy": "mean_reversion",
            "parameters": {"lookback": 5, "entry_z": 1.5, "exit_z": 0.5},
        },
    )
    assert res["metrics"]["closed_trades"] == 1


def test_candle_volumes_void_only_the_bad_candle() -> None:
    from moex_spread_lab.strategies.pair_data import candle_volumes

    vols = candle_volumes(
        [
            "2026-06-01 10:00:00",
            "2026-06-01 11:00:00",
            "2026-06-02 10:00:00",
            "2026-06-03 10:00:00",
        ],
        [100, "N/A", 10**400, 50],
    )
    assert vols == {
        "2026-06-01T10:00:00": 100.0,
        "2026-06-01T11:00:00": None,
        "2026-06-02T10:00:00": None,
        "2026-06-03T10:00:00": 50.0,
    }


def test_catalog_missing_h1_reports_diagnostics_without_filenames(tmp_path: Path) -> None:
    from moex_spread_lab.strategies.pair_screener.catalog import catalog

    pair = PAIRS[0]
    inputs = ScreenerInputs(tmp_path)

    h1_cat = catalog(inputs, registry=(pair,), timeframe="1h")
    h1_entry = h1_cat["pairs"][0]
    for reason in h1_entry["data_reasons"].values():
        assert ".json" not in reason
    diag_h1 = h1_entry["data_diagnostics"]
    assert diag_h1 is not None
    assert diag_h1["code"] in {"h1_outside_known_paths", "no_local_file"}
    assert diag_h1["code"] == "h1_outside_known_paths"
    assert diag_h1["timeframe"] == "1h"
    assert diag_h1["secid"] in {pair["near"], pair["far"]}
    assert diag_h1["expected_paths"]
    assert diag_h1["action"] == "run_intake"

    d1_cat = catalog(inputs, registry=(pair,), timeframe="1d")
    d1_entry = d1_cat["pairs"][0]
    for reason in d1_entry["data_reasons"].values():
        assert ".json" not in reason
    diag_d1 = d1_entry["data_diagnostics"]
    assert diag_d1 is not None
    assert diag_d1["code"] == "no_local_file"
    assert diag_d1["timeframe"] == "1d"


def test_pair_and_calendar_consumers_agree_across_h1_locations(tmp_path: Path) -> None:
    from moex_spread_lab.data.lake.market_store import MarketDataStore
    from moex_spread_lab.strategies.calendar.h1_candles import read_h1_candles

    pair = PAIRS[0]
    secid = pair["near"]
    for rel_dir in ("data/w1/candles-screen", "data/w1/candles", "data/w1/candles/1h"):
        case_root = tmp_path / rel_dir.replace("/", "_")
        target = case_root / rel_dir / f"{secid}_1h.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(
                {
                    "schema_version": "iss-candles.v1",
                    "secid": secid,
                    "interval": 60,
                    "rows": [
                        {
                            "begin": "2026-06-01 10:00:00",
                            "open": 100.0,
                            "close": 101.0,
                            "volume": 200,
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        inputs = ScreenerInputs(case_root)
        assert inputs.candles(pair["pair_id"], secid, "1h") == target.resolve()
        store = MarketDataStore(case_root)
        loaded, err = read_h1_candles(case_root, store, secid, {}, allow_fetch=False)
        assert err is None
        assert loaded is not None


def test_catalog_diagnostics_codes_conform_to_web_enum(tmp_path: Path) -> None:
    from moex_spread_lab.strategies.pair_screener.catalog import catalog

    allowed_codes = {
        "no_local_file",
        "h1_outside_known_paths",
        "invalid_data",
        "intraday_not_supported",
        "few_observations",
        "unknown",
    }
    pair = PAIRS[0]
    inputs = ScreenerInputs(tmp_path)
    cat = catalog(inputs, registry=(pair,), timeframe="1h")
    entry = cat["pairs"][0]
    diag = entry["data_diagnostics"]
    assert diag is not None
    assert diag["code"] == "h1_outside_known_paths"
    assert diag["code"] in allowed_codes
    for reason in entry["data_reasons"].values():
        assert ".json" not in reason


def test_catalog_derives_unavailability_from_manifest_cold_start(tmp_path: Path) -> None:
    from moex_spread_lab.data.lake.inputs_manifest import write_inputs_manifest
    from moex_spread_lab.strategies.pair_screener.catalog import catalog

    pair = PAIRS[0]
    written = write_inputs_manifest(tmp_path, registry=(pair,))
    inputs = ScreenerInputs(tmp_path)
    cat = catalog(inputs, registry=(pair,), timeframe="1h")
    assert cat["manifest_sha256"] == written["manifest_sha256"]
    entry = cat["pairs"][0]
    assert entry["status"] == "intake_required"
    assert entry["proof_strategies"] == {"mean_reversion": False, "funding_only": False}
    assert entry["data_diagnostics"]["code"] == "h1_outside_known_paths"


def test_catalog_blocks_missing_terms_before_proof_despite_existing_candles(tmp_path):
    from moex_spread_lab.strategies.pair_screener.catalog import catalog

    _write_fixture(tmp_path)
    inputs = ScreenerInputs(tmp_path)
    payload = json.loads(inputs.contracts.read_text())
    payload["instruments"] = [r for r in payload["instruments"] if r["secid"] != "CRZ6"]
    inputs.contracts.write_text(json.dumps(payload))
    entry = catalog(
        inputs, registry=(next(p for p in PAIRS if p["pair_id"] == "CNYRUBF/CRZ6"),), timeframe="1d"
    )["pairs"][0]
    assert entry["observations"] >= 2
    assert entry["status"] == "intake_required"
    assert entry["data_diagnostics"]["code"] == "contract_terms_missing"
    assert not any(entry["proof_strategies"].values())
    assert "CRZ6" in entry["data_reasons"]["mean_reversion"]


def test_normalizer_rejects_implicit_json_path(tmp_path: Path) -> None:
    with pytest.raises(normalization_module.ScreenError, match="validated BarSeries"):
        normalization_module._validated_series(tmp_path / "candles.json")


def test_pair_catalog_has_no_preliminary_screens(tmp_path):
    from moex_spread_lab.strategies.pair_screener.catalog import catalog

    _write_fixture(tmp_path)
    inputs = ScreenerInputs(tmp_path)
    pair = next(p for p in PAIRS if p["pair_id"] == "CNYRUBF/CRZ6")
    baseline = catalog(inputs, registry=(pair,))["pairs"][0]
    for secid in (pair["near"], pair["far"]):
        path = inputs.candles(pair["pair_id"], secid)
        doc = json.loads(path.read_text())
        for row in doc["rows"]:
            row["volume"] = 0
            row["close"] = 999999
        path.write_text(json.dumps(doc))
    candidate = catalog(ScreenerInputs(tmp_path), registry=(pair,))["pairs"][0]
    assert candidate["strategies"] == baseline["strategies"]
    assert candidate["proof_strategies"] == baseline["proof_strategies"]
    assert candidate["status"] == baseline["status"]
    for field in (
        "max_pair_margin_rub",
        "current_margin_pct",
        "passes_capital_screen",
        "tradable_every_day",
        "min_daily_volume_rule",
        "min_leg_daily_volume",
    ):
        assert field not in candidate
