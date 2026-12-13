"""Edge-case regression tests for funding carry windows, config validation, regimes, and causal fees."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from moex_spread_lab.strategies.funding_carry.engine import (
    _expiry_windows,
    _parse_cfg,
    build_carry_strategy,
)
from moex_spread_lab.strategies.funding_carry.study import (
    CARRY_SCHEMA,
    FUNDING_REGIMES,
    CarryStrategyError,
    _funding_regime,
)
from strategy_fixtures import write_lqdt_lineage, write_near_far_contracts


class CarryEdgeCasesTests(unittest.TestCase):
    def test_expiry_windows_rejects_truncated_data_two_weeks_before_expiry(self) -> None:
        early = [{"date": f"2026-11-{18 + i:02d}"} for i in range(12)] + [
            {"date": "2026-12-01"},
            {"date": "2026-12-02"},
            {"date": "2026-12-03"},
        ]
        _, start_early, status_early = _expiry_windows(early, "CRZ6", "2026-12-17", 5, 10)
        self.assertIsNone(start_early)
        self.assertEqual(status_early, "not_observable_in_input_window")

        full = [{"date": f"2026-12-{3 + i:02d}"} for i in range(14)]
        _, start_full, status_full = _expiry_windows(full, "CRZ6", "2026-12-17", 5, 10)
        self.assertEqual(start_full, "2026-12-07")
        self.assertEqual(status_full, "observed_common_eod_calendar")

    def test_parse_cfg_rejects_nan_fractional_int_and_string_bool(self) -> None:
        for bad in (
            {"initial_capital": float("nan")},
            {"slippage_ticks": float("inf")},
            {"execution_delay_rows": 0.9, "strategy_variant": "funding_only"},
            {"cash_in_lqdt": "false"},
        ):
            with self.assertRaises(CarryStrategyError):
                _parse_cfg(bad)
        with self.assertRaises(TypeError):
            _parse_cfg({"quantity": 1})

    def test_funding_regime_returns_none_before_first_effective_date(self) -> None:
        self.assertIsNone(_funding_regime("2023-01-01", FUNDING_REGIMES))
        reg = _funding_regime("2023-08-22", tuple(reversed(FUNDING_REGIMES)))
        assert reg is not None
        self.assertEqual(reg["id"], "cnyrubf-k1-003-k2-035")

    def test_carry_tariff_fees_are_prefix_causal_not_priced_from_last_row(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dates = [f"2026-01-{day:02d}" for day in range(1, 9)]
            bm = write_lqdt_lineage(
                root / "lqdt.json", {d: 1.0 + i * 0.0001 for i, d in enumerate(dates)}
            )
            contracts = write_near_far_contracts(root / "contracts.json")
            import json

            doc = json.loads(contracts.read_text())
            for inst in doc["instruments"]:
                inst["tariff_group"] = "currency"
            contracts.write_text(json.dumps(doc))

            def make_study(last_settle: float) -> dict:
                rows = [
                    {
                        "date": d,
                        "near_settle": last_settle if i == len(dates) - 1 else 11.0,
                        "far_settle": (last_settle + 0.2) if i == len(dates) - 1 else 11.2,
                        "basis_far_minus_near": 0.2,
                        "daily_funding_received_short_near": -5.0 if i == 5 else 2.0,
                        "daily_gross_carry_pnl": -5.0 if i == 5 else 2.0,
                        "funding_known_on": dates[max(0, i - 1)],
                        "near_volume": 100,
                        "far_volume": 100,
                    }
                    for i, d in enumerate(dates)
                ]
                return {"schema_version": CARRY_SCHEMA, "near": "NEAR", "far": "FAR", "rows": rows}

            opts = {
                "transaction_cost_scenario": "tariff",
                "warmup_observations": 2,
                "strategy_variant": "funding_only",
                "execution_delay_rows": 0,
            }
            r1 = build_carry_strategy(make_study(11.0), bm, contracts, **opts)
            r2 = build_carry_strategy(make_study(25.0), bm, contracts, **opts)
            self.assertGreater(len(r1["trades"]), 0)
            self.assertEqual(
                r1["trades"][0]["transaction_costs"], r2["trades"][0]["transaction_costs"]
            )
            self.assertNotEqual(
                r1["cost_scenario"]["entry_cost"],
                r2["cost_scenario"]["entry_cost"],
            )


if __name__ == "__main__":
    unittest.main()
