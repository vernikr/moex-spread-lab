"""Primary chart is visible while single-window plateau is still computing."""

import threading
from unittest.mock import patch

from _harness import CAL_URL, expect, ready, serve_fixture, temporary_root

from moex_spread_lab.proof import proof_search
from proof_fixtures import two_calendar_windows

MESSAGE = "progressive chart smoke passed"


def scenario(browser):
    entered, release = threading.Event(), threading.Event()
    original = proof_search._plateau

    def blocked_plateau(case, progress):
        entered.set()
        if not release.wait(20):
            raise RuntimeError("plateau test was not released")
        return original(case, progress)

    with (
        temporary_root() as root,
        patch.object(proof_search, "_plateau", blocked_plateau),
        serve_fixture(root, two_calendar_windows) as base,
    ):
        context = browser.new_context()
        page = context.new_page()
        try:
            page.goto(base + CAL_URL, wait_until="domcontentloaded")
            assert entered.wait(10)
            expect(page.locator("#period-result")).to_be_visible(timeout=10000)
            assert page.evaluate("payload.run_id && !payload.plateau")
            assert page.evaluate(
                "import('/static/js/state.js').then(m => !!m.state.proofController)"
            )
            release.set()
            ready(page)
            assert page.evaluate("!!payload.plateau")
        finally:
            release.set()
            context.close()
