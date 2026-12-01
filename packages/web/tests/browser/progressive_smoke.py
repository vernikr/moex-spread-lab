"""Primary chart appears before plateau; old requests cannot overwrite a switched window."""

import threading
from unittest.mock import patch

from _harness import CAL_URL, expect, ready, serve_fixture, temporary_root

from moex_spread_lab.web import routes_proof
from proof_fixtures import two_calendar_windows

MESSAGE = "progressive chart smoke passed"


def scenario(browser):
    entered, release = threading.Event(), threading.Event()
    original = routes_proof.single_plateau
    requests = []

    def blocked_plateau(service, selection, **kwargs):
        if not entered.is_set():
            entered.set()
            if not release.wait(20):
                raise RuntimeError("plateau test was not released")
        return original(service, selection, **kwargs)

    with (
        temporary_root() as root,
        patch.object(routes_proof, "single_plateau", blocked_plateau),
        serve_fixture(root, two_calendar_windows) as base,
    ):
        context = browser.new_context()
        page = context.new_page()
        page.on("request", lambda req: requests.append(req) if "/api/proof/" in req.url else None)
        try:
            page.goto(base + CAL_URL, wait_until="domcontentloaded")
            assert entered.wait(10)
            expect(page.locator("#period-result")).to_be_visible(timeout=10000)
            assert page.evaluate("payload.run_id && !payload.plateau")
            assert page.evaluate("payload.selection.pair") == "SRH3/SRM3"
            runs = [r for r in requests if r.url.endswith("/api/proof/run")]
            assert runs and runs[0].post_data_json["include_plateau"] is False
            first_id = page.evaluate("payload.run_id")
            with page.expect_event(
                "requestfailed",
                predicate=lambda req: (
                    req.url.endswith("/api/proof/plateau")
                    and req.post_data_json.get("pair") == "SRH3/SRM3"
                ),
                timeout=10000,
            ):
                page.locator(
                    '#window-list tr[data-leaf="calendar_native|SR|SRM3/SRU3"] button'
                ).click()
            page.wait_for_function("() => payload?.selection.pair === 'SRM3/SRU3'", timeout=10000)
            assert page.evaluate("payload.run_id") != first_id
            release.set()
            ready(page)
            # The primary chart can be ready while its replacement plateau is still in flight.
            page.wait_for_function(
                "() => payload?.selection.pair === 'SRM3/SRU3' && !!payload.plateau",
                timeout=10000,
            )
            assert page.evaluate("payload.selection.pair") == "SRM3/SRU3"
            assert page.evaluate("!!payload.plateau"), {
                "status": page.locator("#status").text_content()
                if page.locator("#status").count()
                else None,
                "requests": [
                    (r.url, r.post_data) for r in requests if r.url.endswith("/api/proof/plateau")
                ],
                "state": page.evaluate(
                    "import('/static/js/state.js').then(m => ({id:m.state.analysisRequestId, busy:!!m.state.proofController, chartWithLamps:m.state.chartWithLamps}))"
                ),
            }
            plateaus = [r for r in requests if r.url.endswith("/api/proof/plateau")]
            assert len(plateaus) >= 2
            assert all(r.post_data_json.get("scope") == "single" for r in plateaus)
        finally:
            release.set()
            context.close()


if __name__ == "__main__":
    from _harness import standalone

    standalone(scenario)
