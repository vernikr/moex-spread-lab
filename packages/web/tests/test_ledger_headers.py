"""Ledger headings describe bar-level values without changing the export contract."""

import re
from pathlib import Path

STATIC = Path(__file__).resolve().parents[1] / "src/moex_spread_lab/web/static"


def test_ledger_headings_and_alignment():
    source = (STATIC / "js/ledger.js").read_text(encoding="utf-8")
    headings = re.search(r"const headers = \[(.*?)\];", source, re.S)
    assert headings
    assert "'P&L бара'" in headings.group(1)
    assert "₽" not in headings.group(1)
    assert "l === 'P&L бара' ? 'num' : ''" in source
    assert re.search(r"th\.num\s*\{\s*text-align:\s*right", (STATIC / "css/layout.css").read_text())
    assert "'day_pnl_rub'" in source
