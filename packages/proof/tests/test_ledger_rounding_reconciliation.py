"""Displayed trade rounding must not hide real drift in the sized journal."""

from math import fsum

from moex_spread_lab.proof.pair_payload import apply_raw_trade_totals


def test_unrounded_aggregate_reconciles_without_mutating_trades_or_journal():
    from copy import deepcopy

    trades = [
        {"gross_rub": 0.0, "costs_rub": 0.0, "net_rub": 0.0, "lqdt_on_margin_rub": 0.0}
        for _ in range(3)
    ]
    ledger = [{"cumulative_net_rub": 0.01}]
    original_trades, original_ledger = deepcopy(trades), deepcopy(ledger)
    summary = {}
    apply_raw_trade_totals(summary, trades, ledger, (0.012, 0.0, 0.012))
    assert summary["net_rub"] == 0.01
    assert summary["ledger_reconciliation_rub"] == 0.0
    assert summary["displayed_trade_net_rounding_delta_rub"] == -0.01
    assert trades == original_trades and ledger == original_ledger

    # A real drift is still reported, never suppressed as rounding.
    ledger[-1]["cumulative_net_rub"] = 0.03
    apply_raw_trade_totals(summary, trades, ledger, (0.012, 0.0, 0.012))
    assert summary["ledger_reconciliation_rub"] == -0.02


def test_proof_summary_reconciles_with_the_sized_journal(tmp_path):
    from funding_fixtures import fixture, request
    from moex_spread_lab.proof.proof_search import research_run
    from moex_spread_lab.proof.service import ProofService

    fixture(tmp_path)
    service = ProofService(tmp_path)
    try:
        result = research_run(service, request(), optimize=False, include_plateau=False)
    finally:
        service.close()
    summary = result["summary"]
    assert summary["trades"] == len(result["trades"])
    # The sized account is the only journal: displayed summaries are the raw sums of it.
    assert summary["net_rub"] == round(
        fsum(trade["gross_rub"] - trade["costs_rub"] for trade in result["trades"]), 2
    )
    assert summary["ledger_reconciliation_rub"] == round(
        summary["net_rub"] - result["ledger"][-1]["cumulative_net_rub"], 2
    )


def test_funding_ledger_accepts_overlapping_trade_dates():
    """Overlapping entry/exit dates now coexist in the portfolio journal (#508).

    The funding ledger groups same-day entries/exits and tracks held quantity
    across all open trades; it no longer rejects a second same-date entry.
    """
    from moex_spread_lab.proof.ledger_blocks import funding_ledger

    def trade(number, entry, exit_):
        return {
            "number": number,
            "quantity": number,
            "entry": {"date": entry, "costs": {}},
            "exit": {"date": exit_, "costs": {}},
            "open_at_end": False,
        }

    row = {
        "date": "2026-01-05",
        "gross_pnl_increment": 0.0,
        "daily_funding_included_rub": 0.0,
        "position": True,
    }
    # No exception: both same-date trades are replayed as an open portfolio.
    ledger = funding_ledger(
        [row],
        [
            trade(1, "2026-01-05", "2026-01-07"),
            trade(2, "2026-01-05", "2026-01-09"),
        ],
    )
    assert ledger[0]["quantity"] == 3
    ledger2 = funding_ledger(
        [row],
        [
            trade(1, "2026-01-05", "2026-01-09"),
            trade(2, "2026-01-06", "2026-01-09"),
        ],
    )
    assert ledger2[0]["quantity"] == 1


def test_funding_ledger_books_same_day_exit_cost_once() -> None:
    from moex_spread_lab.proof.ledger_blocks import funding_ledger

    day = "2026-01-05"
    row = {
        "date": day,
        "gross_pnl_increment": 0.0,
        "daily_funding_included_rub": 0.0,
        "position": False,
    }
    trade = {
        "number": 1,
        "quantity": 1,
        "entry": {"date": day, "costs": {"broker": 2.0}},
        "exit": {"date": day, "costs": {"broker": 3.0}},
        "open_at_end": False,
    }
    ledger = funding_ledger([row], [trade])
    assert ledger[0]["costs_rub"] == 5.0
    assert ledger[0]["cumulative_net_rub"] == -5.0


def test_funding_ledger_replays_partial_exit_quantities_and_costs() -> None:
    from moex_spread_lab.proof.ledger_blocks import funding_ledger

    days = ["2026-01-05", "2026-01-06", "2026-01-07"]
    rows = [
        {
            "date": day,
            "gross_pnl_increment": 0.0,
            "daily_funding_included_rub": 0.0,
            "position": i < 2,
        }
        for i, day in enumerate(days)
    ]
    trade = {
        "number": 1,
        "quantity": 5,
        "entry": {"date": days[0], "costs": {"broker": 1.0}},
        "exit": {"date": days[2], "costs": {"broker": 5.0}},
        "open_at_end": False,
        "exit_liquidity_delay_bars": 1,
        "exit_fills": [
            {
                "date": days[1],
                "quantity": 2,
                "remaining_quantity": 3,
                "costs": {"broker": 2.0},
                "kind": "partial",
                "executed": True,
            },
            {
                "date": days[2],
                "quantity": 3,
                "remaining_quantity": 0,
                "costs": {"broker": 3.0},
                "kind": "final",
                "executed": True,
            },
        ],
    }

    ledger = funding_ledger(rows, [trade])
    assert [row["quantity"] for row in ledger] == [5, 3, 0]
    assert [row["costs_rub"] for row in ledger] == [1.0, 2.0, 3.0]
    assert ledger[0]["event"] == "ENTRY #1"
    assert ledger[1]["event"] == "PARTIAL EXIT #1: 2"
    assert ledger[2]["event"] == "FINAL EXIT #1: 3"
