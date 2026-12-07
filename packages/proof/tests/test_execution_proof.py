import json
import unittest

from moex_spread_lab.core.settings import ResearchSettings
from moex_spread_lab.proof.service import ProofService
from perf_equivalence_fixtures import temporary_workspace
from workspace_fixtures import END, START, build_pair_root

MEAN_REVERSION_REQUEST = {
    "universe": "pair_screen",
    "pair": "CNYRUBF/CRZ6",
    "strategy": "mean_reversion",
    "sizing": "max_affordable",
    "parameters": {"entry_z": 1.5, "exit_z": 0.3, "lookback": 20},
}


class ExecutionProofTests(unittest.TestCase):
    def setUp(self):
        self.root = temporary_workspace(self, build_pair_root)
        self.proof = ProofService(self.root)

    def test_catalog_lists_both_universes_and_pair_availability(self):
        catalog = self.proof.catalog()
        self.assertIn("pair_screen", catalog)
        self.assertIn("universes", catalog)
        pair = next(
            item for item in catalog["pair_screen"]["pairs"] if item["id"] == "CNYRUBF/CRZ6"
        )
        self.assertEqual(pair["strategies"], {"mean_reversion": True, "funding_only": True})
        # calendar block degrades gracefully when the calendar cache is absent
        self.assertIn("assets", catalog)

    def test_mean_reversion_proof_reconciles(self):
        result = self.proof.proof(MEAN_REVERSION_REQUEST)
        json.dumps(result, allow_nan=False)
        self.assertEqual(result["schema_version"], "execution-proof.v1")
        self.assertEqual(result["universe"], "pair_screen")
        self.assertGreaterEqual(len(result["trades"]), 1)
        summary = result["summary"]
        self.assertEqual(summary["ledger_reconciliation_rub"], 0.0)
        self.assertEqual(summary["fx_point_value_drift_rub"], None)
        self.assertEqual(summary["cost_totals"]["broker"], 0.0)
        ledger_costs = round(sum(row["costs_rub"] for row in result["ledger"]), 2)
        self.assertAlmostEqual(ledger_costs, round(summary["costs_rub"], 2), delta=0.02)
        self.assertAlmostEqual(
            result["ledger"][-1]["cumulative_net_rub"], summary["net_rub"], delta=0.02
        )
        self.assertEqual(summary["closed_trades"] + summary["open_positions"], summary["trades"])
        self.assert_funding_reconciles(result)
        components = sum(
            sum((trade["entry"]["costs"] or {}).values())
            + sum((trade["exit"]["costs"] or {}).values())
            for trade in result["trades"]
        )
        self.assertAlmostEqual(components, summary["costs_rub"], delta=0.02)
        first = result["trades"][0]
        for trade in result["trades"]:
            self.assertIn("planned_exit", trade)
            self.assertTrue(trade["exit_fills"])
            self.assertEqual(
                sum(fill["quantity"] for fill in trade["exit_fills"] if fill["executed"]),
                trade["closed_quantity"],
            )
        self.assertEqual(first["entry"]["near_volume"], 5000)
        self.assertGreater(first["entry"]["costs"]["exchange_clearing"], 0)
        self.assertEqual(first["signal"]["kind"], "z")

    def assert_funding_reconciles(self, result):
        funding_rows = [row for row in result["series"] if row["funding_rub"] is not None]
        self.assertTrue(funding_rows)
        self.assertTrue(any(row["funding_rub"] != 0 for row in funding_rows))
        self.assertTrue(
            all(row["funding_swaprate_rub_per_unit"] is not None for row in funding_rows)
        )
        self.assertTrue(
            any(
                trade["funding_rub"] is not None and trade["funding_rub"] != 0
                for trade in result["trades"]
            )
        )
        for trade in result["trades"]:
            if trade["funding_rub"]:
                expected_sign = -1 if trade["direction_detail"] == "long_near_short_far" else 1
                self.assertEqual(1 if trade["funding_rub"] > 0 else -1, expected_sign)
        self.assertAlmostEqual(
            sum(row["funding_rub"] or 0 for row in result["ledger"]),
            sum(trade["funding_rub"] or 0 for trade in result["trades"]),
            delta=0.02,
        )

    def test_zero_volume_leg_remains_in_signals_and_marks_but_cannot_open(self):
        far_path = self.root / "data/w1/candles/CRZ6_1d.json"
        payload = json.loads(far_path.read_text())
        zero_day = payload["rows"][30]["begin"][:10]
        payload["rows"][30]["volume"] = 0
        far_path.write_text(json.dumps(payload))
        result = self.proof.proof(MEAN_REVERSION_REQUEST)
        journal_row = next(row for row in result["series"] if row["date"] == zero_day)
        journal_ledger = next(row for row in result["ledger"] if row["date"] == zero_day)
        self.assertEqual(journal_row["far_volume"], 0)
        self.assertFalse(journal_row["volume_eligible"])
        self.assertIsNotNone(journal_row["signal_z"])
        self.assertNotEqual(journal_ledger["mark_pnl_rub"], 0)
        self.assertTrue(all(trade["entry"]["date"] != zero_day for trade in result["trades"]))

    def test_series_and_fills_spread_is_relative_to_far_contract_value(self):
        result = self.proof.proof(MEAN_REVERSION_REQUEST)
        far_mult = 1 / 0.001  # tick_value / tick_size from the fixture's current-intake.json
        for row in result["series"]:
            self.assertAlmostEqual(
                row["spread_rel"], row["spread"] / (row["far"] * far_mult) * 100, delta=1e-4
            )
            self.assertAlmostEqual(
                row["spread_open_rel"],
                (row["near_open"] * far_mult - row["far_open"] * far_mult)
                / (row["far_open"] * far_mult)
                * 100,
                delta=1e-4,
            )
        for trade in result["trades"]:
            for side in ("entry", "exit"):
                block = trade[side]
                self.assertAlmostEqual(
                    block["spread_fill_rel"],
                    block["spread_fill"] / (block["far_price"] * far_mult) * 100,
                    delta=1e-4,
                )

    def test_deterministic_run_id_and_parameter_sensitivity(self):
        base = dict(MEAN_REVERSION_REQUEST)
        first = self.proof.proof(base)
        self.assertEqual(first["run_id"], self.proof.proof(base)["run_id"])
        other = self.proof.proof({**base, "parameters": {**base["parameters"], "entry_z": 1.9}})
        self.assertNotEqual(first["run_id"], other["run_id"])

    def test_carry_auto_sizing_preserves_sub_kopeck_unit_funding(self):
        cache_path = self.root / "data/carry-history-cache" / f"CNYRUBF-{START}-{END}-0.json"
        doc = json.loads(cache_path.read_text())
        sr_idx = doc["payload"]["history"]["columns"].index("SWAPRATE")
        for row in doc["payload"]["history"]["data"]:
            row[sr_idx] = 0.000004
        cache_path.write_text(json.dumps(doc))
        settings = ResearchSettings(initial_capital_rub=60_000.0)
        auto_req = {
            "universe": "pair_screen",
            "pair": "CNYRUBF/CRZ6",
            "strategy": "funding_only",
            "sizing": "max_affordable",
            "initial_capital_rub": 60_000.0,
            "parameters": {"lookback": 10},
        }
        prep_auto = self.proof.prepare(auto_req, settings=settings)
        auto_res = prep_auto(auto_req, metrics_only=False)
        fast_res = prep_auto(auto_req, metrics_only=True)
        auto_fund = round(sum(r["funding_rub"] or 0 for r in auto_res["ledger"]), 2)
        self.assertGreater(auto_fund, 0.0)
        # Every proof is sized: the fast training replay and the published report
        # share one unit journal, so their funding totals cannot diverge.
        self.assertEqual(
            auto_res["ledger"][-1]["cumulative_net_rub"],
            fast_res["ledger"][-1]["cumulative_net_rub"],
        )
        self.assertGreater(auto_res["summary"]["trades"], 0)


if __name__ == "__main__":
    unittest.main()


def test_partial_exit_fill_payload_survives_pair_enrichment() -> None:
    from moex_spread_lab.proof.sized_payload import _enriched_trade

    days = ["2026-01-05", "2026-01-06", "2026-01-07"]
    indexed = {
        day: {
            "date": day,
            "benchmark_mark_date": day,
            "near_volume": 100,
            "far_volume": 80,
            "spread_volume": None,
        }
        for day in days
    }
    fill = lambda day, spread, costs: {  # noqa: E731
        "date": day,
        "spread_fill": spread,
        "near_price": 100.0 + spread,
        "far_price": 100.0,
        "costs": costs,
    }
    trade = {
        "number": 1,
        "side": "long_spread",
        "quantity": 5,
        "signal": {"kind": "z", "date": days[0], "value": -2.0},
        "entry": fill(days[0], -10.0, {"broker": 1.0}),
        "planned_exit": fill(days[1], -8.0, {}),
        "exit": fill(days[2], -7.0, {"broker": 5.0}),
        "exit_fills": [
            {
                **fill(days[1], -8.0, {"broker": 2.0}),
                "quantity": 2,
                "remaining_quantity": 3,
                "reference_volume": 80.0,
                "reference_volume_source": "legs",
                "volume_cap": 2,
                "kind": "partial",
                "executed": True,
            },
            {
                **fill(days[2], -7.0, {"broker": 3.0}),
                "quantity": 3,
                "remaining_quantity": 0,
                "reference_volume": 80.0,
                "reference_volume_source": "legs",
                "volume_cap": 3,
                "kind": "final",
                "executed": True,
            },
        ],
        "exit_reason": "mean_reversion_exit",
        "open_at_end": False,
        "margin_rub": 500.0,
        "gross_rub": 15.0,
        "funding_rub": 0.0,
        "costs_rub": 6.0,
        "net_rub": 9.0,
        "lqdt_on_margin_rub": 3.25,
        "excess_rub": 5.75,
        "result": "win",
        "closed_quantity": 5,
        "remaining_quantity": 0,
        "exit_liquidity_delay_bars": 1,
    }

    enriched = _enriched_trade(
        trade,
        indexed,
        1.0,
        (days, dict.fromkeys(days, 1.0)),
    )
    assert enriched["planned_exit"]["date"] == days[1]
    assert [item["quantity"] for item in enriched["exit_fills"]] == [2, 3]
    assert [item["remaining_quantity"] for item in enriched["exit_fills"]] == [3, 0]
    assert enriched["exit_fills"][0]["costs"]["broker"] == 2.0
    assert enriched["closed_quantity"] == 5
    assert enriched["remaining_quantity"] == 0
    assert enriched["lqdt_on_margin_rub"] == 3.25
