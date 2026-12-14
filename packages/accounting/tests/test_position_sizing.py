"""Automatic proof sizing: finite cash, causality, costs, ledger quantities, settings."""

import inspect
import math
import tempfile
import time
import unittest
from copy import deepcopy
from pathlib import Path
from typing import Any
from unittest.mock import patch

from moex_spread_lab.accounting.position_sizing import SizingOptions, maximum_quantity, size_proof
from moex_spread_lab.accounting.rounding import round2
from moex_spread_lab.core import _fastcore_loader as loader
from moex_spread_lab.core.settings import (
    ResearchSettings,
    read_settings,
    save_settings,
    settings_path,
)
from moex_spread_lab.core.w0 import W0Error
from unit_fixtures import direct_kernel_metrics, unit_proof


def native_proof(*, entries=((0, 1),)):
    proof, marks, _ = unit_proof(near=(50000, 50000, 50000), entries=entries)
    proof["universe"] = proof["selection"]["universe"] = "calendar_native"
    proof["selection"]["strategy"] = "zscore_mean_reversion"
    proof["contract"] = {
        "margin_rate": 0.005,
        "point_value_rub": 3.0,
        "tick_size": 2.0,
        "tariff_group": "stock",
    }
    for row in proof["series"]:
        row["point_value_rub"] = 3.0
    return proof, marks


def replay(proof, marks, contracts=None, settings=None):
    return size_proof(proof, marks, settings or ResearchSettings(), contracts or {})


def _assert_quantity_invariants(ledger: list[dict]) -> None:
    for row in ledger:
        qty = row["quantity"]
        assert type(qty) is int and qty >= 0, row
        assert (row["position"] == 0) == (qty == 0), row


class MaximumQuantityTests(unittest.TestCase):
    def test_exact_capital_boundary_fees_stress_and_no_form_ceiling(self):
        self.assertEqual(maximum_quantity(30000, 5000, {"fee": 0}), 6)
        self.assertEqual(maximum_quantity(30000, 5000, {"fee": 0.01}), 5)
        self.assertEqual(maximum_quantity(30000, 5000, {"fee": 10}), 5)
        self.assertEqual(maximum_quantity(30000, 31000, {"fee": 0}), 0)
        self.assertEqual(maximum_quantity(0, 5000, {"fee": 0}), 0)
        self.assertEqual(maximum_quantity(30000, 100, {"fee": 0}), 300)
        bad_margins: tuple[Any, ...] = (0, None, -1, math.inf, math.nan, True)
        for margin in bad_margins:
            with self.subTest(margin=margin), self.assertRaises(W0Error):
                maximum_quantity(30000, margin, {"fee": 0})

    def test_every_returned_integer_is_maximal_after_component_rounding(self):
        for budget in (1, 100, 5000, 29999.99, 30000):
            for margin in (0.1, 15.03, 5000):
                for fee in (0, 0.001, 0.0049, 0.015, 32.79):
                    costs = {"exchange_clearing": fee, "slippage": 0.5}
                    q = maximum_quantity(budget, margin, costs)

                    def required(n, margin=margin, costs=costs):
                        return n * margin + 2 * sum(round(v * n, 2) for v in costs.values())

                    self.assertLessEqual(required(q), budget + 1e-9)
                    self.assertGreater(required(q + 1), budget + 1e-9)


class SizingOptionsContractTests(unittest.TestCase):
    def test_public_options_are_keyword_only_and_control_metrics_replay(self):
        unit, marks, contracts = unit_proof()
        self.assertTrue(
            all(
                parameter.kind is inspect.Parameter.KEYWORD_ONLY
                for parameter in inspect.signature(SizingOptions).parameters.values()
            )
        )
        sizing_signature = inspect.signature(size_proof)
        self.assertEqual(
            tuple(sizing_signature.parameters),
            ("unit", "marks", "settings", "contracts", "options"),
        )
        self.assertIs(
            sizing_signature.parameters["options"].kind,
            inspect.Parameter.KEYWORD_ONLY,
        )
        metrics = size_proof(
            deepcopy(unit),
            marks,
            ResearchSettings(),
            contracts,
            options=SizingOptions(metrics_only=True),
        )
        rich = size_proof(deepcopy(unit), marks, ResearchSettings(), contracts)
        self.assertEqual(
            [trade["quantity"] for trade in metrics["trades"]],
            [trade["quantity"] for trade in rich["trades"]],
        )
        self.assertEqual(
            [row["account_value_rub"] for row in metrics["ledger"]],
            [row["account_value_rub"] for row in rich["ledger"]],
        )


class FundedSizingTests(unittest.TestCase):
    def assert_reconciles(self, proof):
        self.assertEqual(proof["summary"]["ledger_reconciliation_rub"], 0)
        self.assertAlmostEqual(
            sum(t["gross_rub"] for t in proof["trades"]),
            sum(r["mark_pnl_rub"] for r in proof["ledger"]),
            places=6,
        )
        self.assertAlmostEqual(
            sum(t["costs_rub"] for t in proof["trades"]),
            sum(r["costs_rub"] for r in proof["ledger"]),
            places=6,
        )
        self.assertEqual(proof["summary"]["net_rub"], proof["ledger"][-1]["cumulative_net_rub"])
        # The published component breakdown must account for every charged rouble.
        self.assertAlmostEqual(
            sum(proof["summary"]["cost_totals"].values()),
            sum(t["costs_rub"] for t in proof["trades"]),
            places=2,
        )

    def test_scan_column_cache_is_not_reused_for_a_different_series(self):
        from moex_spread_lab.accounting.sizing_fast import Terms, _get_or_build_scan_columns

        dates = ["2026-01-01", "2026-01-02"]
        rows_a = [
            {"date": d, "near": 1000, "far": 1000, "spread": float(i), "volume_eligible": True}
            for i, d in enumerate(dates)
        ]
        rows_b = [
            {
                "date": d,
                "near": 1000,
                "far": 1000,
                "spread": float(i) * 10.0,
                "volume_eligible": True,
            }
            for i, d in enumerate(dates)
        ]
        unit, _, contracts = unit_proof()
        terms = Terms(unit, contracts, ResearchSettings())
        marks = dict.fromkeys(dates, 1.0)
        cache: dict = {}
        first = _get_or_build_scan_columns(rows_a, terms, marks, cache, "cut")
        self.assertEqual(list(first[2]), [0.0, 1.0])
        second = _get_or_build_scan_columns(rows_b, terms, marks, cache, "cut")
        self.assertEqual(list(second[2]), [0.0, 10.0])
        self.assertIs(_get_or_build_scan_columns(rows_b, terms, marks, cache, "cut"), second)
        for row in rows_b:
            row.update(spread_volume=100, near_volume=100, far_volume=100)
        five = _get_or_build_scan_columns(rows_b, terms, marks, cache, "volume")
        ten_terms = Terms(unit, contracts, ResearchSettings(entry_volume_cap_percent=10))
        ten = _get_or_build_scan_columns(rows_b, ten_terms, marks, cache, "volume")
        self.assertIsNot(five, ten)
        self.assertEqual(list(five[8]), [5, 5])
        self.assertEqual(list(ten[8]), [10, 10])

    def test_c_metrics_reconstruction_uses_precomputed_volume_caps(self):
        from array import array

        from moex_spread_lab.accounting import sizing_fast
        from moex_spread_lab.accounting.sizing_fast import Terms, _get_or_build_scan_columns

        fastcore = loader.load_fastcore()
        if fastcore is None:
            self.skipTest("_fastcore extension must load for cap-column reconstruction")
        unit, marks, contracts = unit_proof()
        settings = ResearchSettings()
        cache: dict[Any, tuple[Any, ...]] = {}
        scan_key = "cap-reuse"
        columns = _get_or_build_scan_columns(
            unit["series"], Terms(unit, contracts, settings), marks, cache, scan_key
        )
        columns.volume_caps[:] = array("i", [23] * len(unit["series"]))
        with (
            patch(
                "moex_spread_lab.accounting.position_sizing.load_fastcore", return_value=fastcore
            ),
            patch.object(
                sizing_fast,
                "simulate_exit_schedules",
                wraps=sizing_fast.simulate_exit_schedules,
            ) as reconstruct,
        ):
            sized = size_proof(
                unit,
                marks,
                settings,
                contracts,
                options=SizingOptions(metrics_only=True, scan_cache=cache, scan_key=scan_key),
            )
        self.assertTrue(sized["trades"])
        reconstruct.assert_called_once()
        self.assertIs(reconstruct.call_args.kwargs["volume_caps"], columns.volume_caps)
        self.assertTrue(all(trade["exit_fills"] for trade in sized["trades"]))
        self.assertTrue(
            all(
                fill["volume_cap"] == 23
                for trade in sized["trades"]
                for fill in trade["exit_fills"]
            )
        )

    def test_terms_validates_tariff_inputs_once_for_repeated_fill_pricing(self):
        from moex_spread_lab.accounting import costs
        from moex_spread_lab.accounting.sizing_fast import Terms

        proof, _, contracts = unit_proof()
        with (
            patch.object(costs, "_taker_rates", wraps=costs._taker_rates) as validate_rates,
            patch.object(costs, "_fee_segments", wraps=costs._fee_segments) as validate_fees,
        ):
            terms = Terms(proof, contracts, ResearchSettings())
            self.assertEqual(validate_rates.call_count, 1)
            self.assertEqual(validate_fees.call_count, 1)
            for index in range(len(terms.rows)):
                fill = terms.execution_fill(index, at_open=False)
                terms.at_fill(fill, index, at_open=False)
            self.assertEqual(validate_rates.call_count, 1)
            self.assertEqual(validate_fees.call_count, 1)

    def test_a_native_contract_without_a_known_tariff_group_fails_closed(self):
        cases = (
            ("missing", lambda contract: contract.pop("tariff_group")),
            ("unknown", lambda contract: contract.update(tariff_group="nope")),
        )
        for label, mutate in cases:
            for entries in ((), ((0, 1),)):
                with self.subTest(label=label, entries=entries):
                    unit, marks = native_proof(entries=entries)
                    mutate(unit["contract"])
                    with self.assertRaises(W0Error):
                        size_proof(unit, marks, ResearchSettings(), {})

    def test_sizing_does_not_publish_retired_stress_reserves(self):
        proof, marks, contracts = unit_proof()
        sized = size_proof(proof, marks, ResearchSettings(), contracts)
        self.assertNotIn("stress_reserve_enforced", sized["sizing"])
        self.assertNotIn("uncertainty_buffer_basis", sized["sizing"])
        self.assertTrue(
            all("VM-буфер" not in note and "3×ГО" not in note for note in sized["notes"])
        )
        self.assertTrue(all("stress_reserve_enforced" not in t["sizing"] for t in sized["trades"]))
        self.assertEqual(sized["sizing"]["entry_volume_cap_percent"], 5.0)
        self.assertTrue(all(not any(key.startswith("_") for key in t) for t in sized["trades"]))
        self.assertTrue(all(t["sizing"]["reference_volume"] == 1_000_000 for t in sized["trades"]))

    def test_a_missing_exit_mark_fails_closed(self):
        for metrics_only in (False, True):
            with self.subTest(metrics_only=metrics_only):
                proof, marks, contracts = unit_proof()
                del marks[proof["trades"][0]["exit"]["date"]]
                with self.assertRaises(W0Error):
                    size_proof(
                        proof,
                        marks,
                        ResearchSettings(),
                        contracts,
                        options=SizingOptions(metrics_only=metrics_only),
                    )

    def test_a_missing_entry_mark_fails_closed(self):
        proof, marks, contracts = unit_proof()
        del marks[proof["trades"][0]["entry"]["date"]]
        with self.assertRaises(W0Error):
            size_proof(proof, marks, ResearchSettings(), contracts)

    def test_metrics_only_leaves_the_caller_unit_untouched(self):
        unit, marks, contracts = unit_proof()
        before = deepcopy(unit)
        for metrics_only in (True, False):
            size_proof(
                unit,
                marks,
                ResearchSettings(),
                contracts,
                options=SizingOptions(metrics_only=metrics_only),
            )
        self.assertEqual(unit, before)

    def test_native_metrics_only_trades_drop_the_internal_static_scale_flag(self):
        unit, marks = native_proof()
        modes = [("Python", None)]
        if (fastcore := loader.load_fastcore()) is not None:
            modes.insert(0, ("C99", fastcore))

        for label, backend in modes:
            with (
                self.subTest(replay=label),
                patch(
                    "moex_spread_lab.accounting.position_sizing.load_fastcore",
                    return_value=backend,
                ),
            ):
                metrics = size_proof(
                    deepcopy(unit),
                    marks,
                    ResearchSettings(),
                    {},
                    options=SizingOptions(metrics_only=True),
                )
                full = size_proof(
                    deepcopy(unit),
                    marks,
                    ResearchSettings(),
                    {},
                    options=SizingOptions(metrics_only=False),
                )
                metrics_trade, full_trade = metrics["trades"][0], full["trades"][0]
                self.assertFalse(any(key.startswith("_") for key in metrics_trade))
                self.assertFalse(any(key.startswith("_") for key in full_trade))
                self.assertEqual(metrics_trade["gross_rub_static"], full_trade["gross_rub_static"])
                self.assertEqual(
                    full_trade["excess_rub"],
                    round2(full_trade["net_rub"] - full_trade["lqdt_on_margin_rub"]),
                )
                self.assertEqual(
                    full_trade["result"],
                    "win"
                    if full_trade["net_rub"] > 0
                    else "loss"
                    if full_trade["net_rub"] < 0
                    else "flat",
                )

    def test_metrics_only_still_sizes_a_reused_unit_after_an_unaffordable_run(self):
        unit, marks, contracts = unit_proof()
        # A first, deliberately under-funded sizing pass must not leak into the next one.
        poor = size_proof(
            unit,
            marks,
            ResearchSettings(initial_capital_rub=100),
            contracts,
            options=SizingOptions(metrics_only=True),
        )
        self.assertEqual(poor["trades"], [])
        rich = size_proof(
            unit, marks, ResearchSettings(), contracts, options=SizingOptions(metrics_only=True)
        )
        self.assertEqual(len(rich["trades"]), 2)

    def test_a_planned_exit_on_an_ineligible_day_fails_closed(self):
        # Silently keeping the position open used to report a closed trade with no exit costs.
        unit, marks, contracts = unit_proof(entries=((0, 1),))
        unit["series"][1]["exit_eligible"] = False
        for metrics_only in (False, True):
            with self.assertRaises(W0Error):
                size_proof(
                    unit,
                    marks,
                    ResearchSettings(),
                    contracts,
                    options=SizingOptions(metrics_only=metrics_only),
                )

    def test_an_exit_date_outside_the_window_fails_closed(self):
        unit, marks, contracts = unit_proof(entries=((0, 1),))
        unit["trades"][0]["exit"]["date"] = "2027-01-01"
        with self.assertRaises(W0Error):
            size_proof(unit, marks, ResearchSettings(), contracts)

    def test_an_open_position_at_the_end_is_not_required_to_be_exit_eligible(self):
        unit, marks, contracts = unit_proof(entries=((0, 1),))
        unit["trades"][0]["open_at_end"] = True
        unit["series"][1]["exit_eligible"] = False
        proof = size_proof(unit, marks, ResearchSettings(), contracts)
        self.assertEqual(proof["summary"]["open_positions"], 1)
        self.assertEqual(proof["summary"]["closed_trades"], 0)

    def test_losses_resize_the_next_entry_but_never_an_open_position(self):
        unit, marks, contracts = unit_proof()
        proof = replay(unit, marks, contracts)
        self.assertEqual([t["quantity"] for t in proof["trades"]], [5, 4])
        self.assertEqual([r["quantity"] for r in proof["ledger"]], [5, 0, 4, 0])
        self.assertLess(proof["trades"][1]["sizing"]["available_capital_rub"], 25000)
        self.assertEqual(proof["sizing"]["additional_funding_rub"], 0)
        self.assertEqual(unit["trades"][0]["quantity"], 1)  # immutable intents
        self.assert_reconciles(proof)

    def test_profits_do_not_expand_the_original_entry_envelope(self):
        unit, marks, contracts = unit_proof(near=(50000, 51000, 51000, 51000))
        proof = replay(unit, marks, contracts)
        self.assertGreater(proof["ledger"][1]["account_value_rub"], 30000)
        self.assertEqual([t["quantity"] for t in proof["trades"]], [5, 5])
        self.assertEqual(proof["trades"][1]["sizing"]["available_capital_rub"], 30000)
        self.assert_reconciles(proof)

    def test_unaffordable_intents_are_zero_exposure_not_fictional_trades(self):
        unit, marks, contracts = unit_proof(margin=31000)
        proof = replay(unit, marks, contracts)
        self.assertFalse(proof["trades"])
        self.assertEqual(len(proof["skipped_entries"]), 2)
        self.assertTrue(all(t["quantity"] == 0 and t["reason"] for t in proof["skipped_entries"]))
        self.assertTrue(
            all(r["quantity"] == r["costs_rub"] == r["mark_pnl_rub"] == 0 for r in proof["ledger"])
        )
        self.assertTrue(all(r["account_value_rub"] == 30000 for r in proof["ledger"]))
        self.assert_reconciles(proof)

    def test_benchmark_relative_drawdown_no_longer_stops_later_entries(self):
        # The 10k excess-drawdown trigger is gone: a book that falls behind LQDT
        # keeps trading. Only a cash shortfall can stop new entries.
        unit, marks, contracts = unit_proof(near=(50000, 47800, 47800, 48000))
        proof = replay(unit, marks, contracts)
        self.assertEqual(len(proof["trades"]), 2)
        self.assertEqual(proof["skipped_entries"], [])
        self.assertGreaterEqual(proof["summary"]["max_excess_drawdown_rub"], 10000)
        self.assert_reconciles(proof)

    def test_retired_stress_reserves_do_not_reduce_size(self):
        unit, marks, contracts = unit_proof()
        proof = replay(unit, marks, contracts, ResearchSettings())
        self.assertNotIn("passes_capital_screen", proof["window"])
        self.assertEqual([t["quantity"] for t in proof["trades"]], [5, 4])
        self.assert_reconciles(proof)

    def test_python_and_native_metrics_sizing_match_without_screen_settings(self):
        pair, marks, contracts = unit_proof()
        native, native_marks = native_proof()
        for unit, bm, terms in ((pair, marks, contracts), (native, native_marks, {})):
            settings = ResearchSettings()
            full = size_proof(deepcopy(unit), bm, settings, terms)
            compact = size_proof(
                deepcopy(unit), bm, settings, terms, options=SizingOptions(metrics_only=True)
            )
            self.assertEqual(
                [t["quantity"] for t in full["trades"]], [t["quantity"] for t in compact["trades"]]
            )
            self.assertEqual(
                full["ledger"][-1]["cumulative_net_rub"],
                compact["ledger"][-1]["cumulative_net_rub"],
            )
            self.assert_reconciles(full)

    def test_native_slippage_uses_actual_tick_value_once_per_side(self):
        unit, marks = native_proof()
        proof = replay(unit, marks, settings=ResearchSettings(slippage_ticks=2.5))
        t = proof["trades"][0]
        # 3 RUB/point * 2 points/tick; one native spread book, not two legs.
        self.assertEqual(t["entry"]["costs"]["slippage"], 2.5 * 6 * t["quantity"])
        self.assertEqual(proof["summary"]["cost_totals"]["slippage"], 2 * 2.5 * 6 * t["quantity"])
        self.assert_reconciles(proof)

    def test_entry_size_does_not_use_its_close_future_exit_fx_or_benchmark_return(self):
        unit, marks = native_proof(entries=((1, 2),))
        base = replay(unit, marks)
        changed = deepcopy(unit)
        changed["series"][1]["point_value_rub"] = 30.0  # same-day FX close, after entry
        changed["series"][1]["spread"] = 1000000
        changed["trades"][0]["exit"]["far_price"] = 10000000
        changed_marks = dict(marks)
        changed_marks[changed["series"][1]["date"]] = 100.0
        altered = replay(changed, changed_marks)
        self.assertEqual(base["trades"][0]["quantity"], altered["trades"][0]["quantity"])
        self.assertEqual(
            base["trades"][0]["entry"]["costs"], altered["trades"][0]["entry"]["costs"]
        )

    def test_funding_uses_held_quantity_and_is_zero_on_an_exit_before_clearing(self):
        unit, marks, contracts = unit_proof(near=(50000, 50000, 50000, 50000))
        for i, row in enumerate(unit["series"]):
            row["funding_rub"] = 2.0 if i % 2 == 0 else 0.0
            row["funding_contracts"] = 1 if i % 2 == 0 else 0
        proof = replay(unit, marks, contracts)
        for t in proof["trades"]:
            self.assertEqual(t["funding_rub"], 2 * t["quantity"])
        self.assertEqual(proof["ledger"][1]["funding_rub"], 0)
        self.assert_reconciles(proof)

    def test_automatic_account_has_no_former_fifty_contract_ceiling(self):
        unit, marks, contracts = unit_proof(near=(50000, 50000), entries=((0, 1),), margin=100)
        p = replay(unit, marks, contracts)
        self.assertGreater(p["trades"][0]["quantity"], 50)
        self.assert_reconciles(p)

    def test_native_margin_is_recomputed_at_each_entry_not_from_the_future_maximum(
        self,
    ):
        unit, marks = native_proof(entries=((0, 1), (1, 2)))
        unit["series"][1].update(near=200000, far=200000)
        unit["trades"][0]["exit"].update(near_price=200000, far_price=200000)
        unit["trades"][1]["entry"].update(near_price=200000, far_price=200000)
        p = replay(unit, marks)
        self.assertEqual([t["quantity"] for t in p["trades"]], [1])
        self.assertEqual([t["sizing"]["margin_per_pair_rub"] for t in p["trades"]], [15000])
        self.assertEqual(len(p["skipped_entries"]), 1)
        self.assert_reconciles(p)

    def test_native_next_open_exit_never_uses_that_days_later_fx_fixing(self):
        unit, marks = native_proof(entries=((0, 2),))
        unit["series"][1]["spread"] = 100
        unit["series"][1]["point_value_rub"] = 4
        unit["series"][2]["point_value_rub"] = 30
        unit["trades"][0]["exit"]["spread_fill"] = 200
        p = replay(unit, marks)
        t = p["trades"][0]
        self.assertEqual(p["ledger"][1]["mark_pnl_rub"], 100 * 4 * t["quantity"])
        self.assertEqual(p["ledger"][2]["mark_pnl_rub"], 100 * 4 * t["quantity"])
        self.assertEqual(t["exit"]["costs"]["slippage"], 2 * 4 * t["quantity"])
        self.assert_reconciles(p)

    def test_zero_volume_rows_preserve_exposure_and_still_revalue_price_and_margin(
        self,
    ):
        unit, marks = native_proof(entries=((0, 2),))
        unit["series"][1].update(volume_eligible=False, spread=1000000, near=1000000, far=1000000)
        p = replay(unit, marks)
        self.assertGreater(p["ledger"][1]["posted_margin_rub"], p["ledger"][0]["posted_margin_rub"])
        self.assertNotEqual(p["ledger"][1]["mark_pnl_rub"], 0)
        self.assertEqual(p["ledger"][0]["quantity"], p["ledger"][1]["quantity"])
        self.assertEqual(p["summary"]["cash_shortfall_rows"], 0)
        self.assert_reconciles(p)

    def test_prior_exit_changes_same_row_resources_before_resizing(self):
        unit, marks, contracts = unit_proof(entries=((0, 1), (1, 3)))
        p = replay(unit, marks, contracts)
        self.assertEqual([t["quantity"] for t in p["trades"]], [5, 4])
        self.assertIn("EXIT #1 + ENTRY #2", p["ledger"][1]["event"])
        self.assert_reconciles(p)
        # The same-row exit frees margin, so the next entry is sized on the new
        # resources; crossing 10k behind LQDT no longer stops it.
        unit, marks, contracts = unit_proof(
            near=(50000, 47800, 47800, 48000), entries=((0, 1), (1, 3))
        )
        p = replay(unit, marks, contracts)
        self.assertEqual(len(p["trades"]), 2)
        self.assertEqual(p["skipped_entries"], [])
        self.assert_reconciles(p)

    def test_rejected_funding_intents_cannot_receive_unit_portfolios_payments(self):
        unit, marks, contracts = unit_proof(margin=31000)
        for row in unit["series"]:
            row.update(funding_rub=300, funding_contracts=1)
        p = replay(unit, marks, contracts)
        self.assertTrue(all(r["funding_rub"] == r["funding_contracts"] == 0 for r in p["series"]))
        self.assertEqual(p["summary"]["gross_rub"], 0)
        self.assert_reconciles(p)

    def test_terminal_mark_retains_final_funding_and_the_existing_cost_convention(self):
        for funding_only in (False, True):
            with self.subTest(funding_only=funding_only):
                unit, marks, contracts = unit_proof(
                    near=(50000, 50000, 50000, 50000), entries=((0, 3),)
                )
                unit["trades"][0]["open_at_end"] = True
                unit["series"][-1].update(funding_rub=2, funding_contracts=1)
                if funding_only:
                    unit["selection"].update(strategy="funding_only", fill="same_day_settlement")
                p = replay(unit, marks, contracts)
                t = p["trades"][0]
                self.assertEqual(p["summary"]["open_positions"], 1)
                self.assertEqual(t["funding_rub"], 2 * t["quantity"])
                self.assertEqual(
                    t["costs_rub"],
                    sum(t["entry"]["costs"].values()) * (1 if funding_only else 2),
                )
                self.assert_reconciles(p)


class SizingRoundingTests(unittest.TestCase):
    def test_sizing_discards_fixed_template_rounding_disclosures(self):
        proof, marks, contracts = unit_proof()
        for component in ("gross", "costs", "net"):
            proof["summary"][f"displayed_trade_{component}_rounding_delta_rub"] = 42
        result = replay(proof, marks, contracts)
        self.assertFalse(any("rounding_delta" in key for key in result["summary"]))

    def test_sizing_ledger_quantity_on_same_row_exit_and_reentry(self):
        unit, marks, contracts = unit_proof(entries=((0, 1), (1, 3)))
        result = replay(unit, marks, contracts)
        _assert_quantity_invariants(result["ledger"])
        self.assertEqual([t["quantity"] for t in result["trades"]], [5, 4])
        self.assertEqual([r["quantity"] for r in result["ledger"]], [5, 4, 4, 0])
        self.assertEqual(result["ledger"][1]["event"], "EXIT #1 + ENTRY #2")

    def test_sizing_ledger_quantity_on_same_day_entry_and_exit_is_flat(self):
        unit, marks, contracts = unit_proof(near=(50000, 50100, 50100), entries=((1, 1),))
        result = replay(unit, marks, contracts)
        _assert_quantity_invariants(result["ledger"])
        self.assertEqual([t["quantity"] for t in result["trades"]], [5])
        self.assertEqual(
            [(r["position"], r["quantity"]) for r in result["ledger"]], [(0, 0), (0, 0), (0, 0)]
        )

    def test_sizing_ledger_quantity_on_terminal_open_at_end_row(self):
        for funding_only in (False, True):
            with self.subTest(funding_only=funding_only):
                unit, marks, contracts = unit_proof(
                    near=(50000, 50000, 50000, 50000), entries=((0, 3),)
                )
                unit["trades"][0]["open_at_end"] = True
                unit["series"][-1].update(funding_rub=2, funding_contracts=1)
                if funding_only:
                    unit["selection"].update(strategy="funding_only", fill="same_day_settlement")
                result = replay(unit, marks, contracts)
                qty = result["trades"][0]["quantity"]
                _assert_quantity_invariants(result["ledger"])
                self.assertEqual([r["quantity"] for r in result["ledger"]], [qty, qty, qty, 0])
                self.assertEqual(result["trades"][0]["funding_rub"], 2 * qty)

    def test_sizing_ledger_quantity_on_skipped_entry_and_zero_volume_mark_row(self):
        skipped_unit, skipped_marks, skipped_contracts = unit_proof(margin=31000)
        skipped = replay(skipped_unit, skipped_marks, skipped_contracts)
        _assert_quantity_invariants(skipped["ledger"])
        self.assertTrue(skipped["skipped_entries"] and not skipped["trades"])
        self.assertTrue(all(r["quantity"] == 0 for r in skipped["ledger"]))

        unit, marks, contracts = unit_proof(near=(50000, 50100, 50200, 50300), entries=((0, 2),))
        unit["series"][1]["volume_eligible"] = False
        unit["series"][3]["volume_eligible"] = False
        result = replay(unit, marks, contracts)
        qty = result["trades"][0]["quantity"]
        _assert_quantity_invariants(result["ledger"])
        self.assertEqual(
            [(r["position"], r["quantity"]) for r in result["ledger"]],
            [(1, qty), (1, qty), (0, 0), (0, 0)],
        )
        self.assertEqual(result["ledger"][1]["mark_pnl_rub"], 100.0 * qty)


class SameBarRoundTripTests(unittest.TestCase):
    def _same_bar_unit(self, *, bar_eligible: bool):
        unit, marks, contracts = unit_proof(near=(50000, 50100, 50100), entries=((1, 1),))
        unit["series"][1].update(
            volume_eligible=bar_eligible,
            entry_eligible=True,
            exit_eligible=True,
        )
        trade = unit["trades"][0]
        trade["entry"]["spread_fill"] = 10.0
        trade["exit"]["spread_fill"] = 12.0
        return unit, marks, contracts

    def test_same_bar_roundtrip_books_move_on_ineligible_bar_kernel(self):
        unit, marks, contracts = self._same_bar_unit(bar_eligible=False)
        result = replay(unit, marks, contracts)  # Python fallback books it
        fallback_gross = result["trades"][0]["gross_rub"]
        kernel_proof = deepcopy(unit)
        kernel = size_proof(
            kernel_proof,
            marks,
            ResearchSettings(),
            contracts,
            options=SizingOptions(metrics_only=True),
        )
        kernel_gross = kernel["trades"][0]["gross_rub"]
        self.assertEqual(fallback_gross, kernel_gross)
        qty = result["trades"][0]["quantity"]
        self.assertEqual(fallback_gross, round((12.0 - 10.0) * qty, 2))

    def test_exit_bar_not_exit_eligible_raises_public_and_kernel(self):
        # The public entry point refuses such windows up front.
        unit, marks, contracts = unit_proof(
            near=(50000, 50100, 50200, 50300, 50400),
            entries=((0, 3),),
        )
        unit["series"][3]["exit_eligible"] = False
        with self.assertRaises(W0Error):
            size_proof(deepcopy(unit), marks, ResearchSettings(), contracts)

        # The kernel refuses too (defense in depth for direct callers, e.g. plugins):
        # it must not silently leave the position open and misreport "overlap" later.
        if loader.load_fastcore() is None:
            self.skipTest("_fastcore extension must load for the direct-kernel check")
        with self.assertRaisesRegex(ValueError, "exit bar is not exit-eligible"):
            direct_kernel_metrics([1, 1, 1, 0, 1, 1], [100000] * 6, 30000.0)


class SizingSettingsTests(unittest.TestCase):
    def test_settings_migrate_persist_and_reject_invalid_slippage(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = settings_path(root)
            path.parent.mkdir(parents=True, exist_ok=True)
            legacy = '{"validation_percent": 12.5, "allow_failed_volume": false}\n'
            path.write_text(legacy)
            self.assertEqual(read_settings(root)["slippage_ticks"], 1.0)
            self.assertEqual(path.read_text(), legacy)
            save_settings(root, {"slippage_ticks": 2.5})
            self.assertEqual(read_settings(root)["validation_percent"], 12.5)
            self.assertNotIn("allow_failed_volume", read_settings(root))
            for value in (True, False, None, "1", -0.1, 10.1, math.inf, math.nan):
                with self.subTest(value=value), self.assertRaises(W0Error):
                    save_settings(root, {"slippage_ticks": value})
            self.assertEqual(read_settings(root)["slippage_ticks"], 2.5)


class BoundedQuantitySearchTests(unittest.TestCase):
    def test_solver_returns_the_exact_boundary(self):
        from moex_spread_lab.core.constants import ALLOCATION_EPSILON

        def requirement(qty, margin, costs):
            return margin * qty + 2 * sum(round(v * qty, 2) for v in costs.values())

        for budget in (0.5, 1.0, 2500.0, 30000.0, 123456.78):
            for margin in (2500.0, 100.0, 1.0):
                for costs in (
                    {},
                    {"broker": 1.0},
                    {"exchange_clearing": 0.3, "broker": 1.7, "slippage": 0.11},
                ):
                    with self.subTest(budget=budget, margin=margin, costs=costs):
                        qty = maximum_quantity(budget, margin, costs)
                        self.assertLessEqual(
                            requirement(qty, margin, costs), budget + ALLOCATION_EPSILON
                        )
                        self.assertGreater(
                            requirement(qty + 1, margin, costs), budget + ALLOCATION_EPSILON
                        )

    def test_extreme_budget_to_margin_ratio_is_bounded(self):
        from moex_spread_lab.core.constants import SIZING_QUANTITY_CEILING

        started = time.monotonic()
        self.assertEqual(maximum_quantity(1e300, 2500.0, {"broker": 1.0}), SIZING_QUANTITY_CEILING)
        self.assertEqual(maximum_quantity(1e300, 1e-9, {}), SIZING_QUANTITY_CEILING)
        self.assertLess(time.monotonic() - started, 2.0)

    def test_kernel_and_python_stop_at_the_same_ceiling(self):
        from moex_spread_lab.core.constants import SIZING_QUANTITY_CEILING

        if loader.load_fastcore() is None:
            self.skipTest("_fastcore extension must load for the direct-kernel check")
        _, trades = direct_kernel_metrics([1] * 6, [10_000_000] * 6, 1e300)
        self.assertEqual(trades[0][1], SIZING_QUANTITY_CEILING)
        self.assertEqual(trades[0][1], maximum_quantity(1e300, 2500.0, {}))


def test_calendar_proxy_slippage_is_per_order_including_partial_exits():
    for price_source in ("synthetic_leg_proxy", "native_h1_spread"):
        proof, marks = native_proof(entries=((0, 1),))
        proof["selection"]["price_source"] = price_source
        for row in proof["series"][1:]:
            row.update(spread_volume=20, near_volume=20, far_volume=20)
        sized = replay(proof, marks, settings=ResearchSettings(initial_capital_rub=100000))
        trade = sized["trades"][0]
        assert trade["quantity"] > 1
        assert trade["entry"]["costs"]["slippage"] == trade["quantity"] * 6
        assert trade["entry"]["costs"]["exchange_clearing"] == round2(
            trade["quantity"] * 2 * 50000 * 3 * 0.0198 / 100
        )
        fills = [fill for fill in trade["exit_fills"] if fill["executed"]]
        assert len(fills) >= 2
        for fill in fills:
            assert fill["costs"]["slippage"] == fill["quantity"] * 6
