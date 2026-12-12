"""The picker never silently mixes proof results from two mart generations."""

import json

from _harness import PAIR_URL, ready, serve_fixture, temporary_root

from mart_http_fixtures import publish_fixture_mart
from proof_fixtures import two_calendar_windows

MESSAGE = "epoch isolation smoke passed"


def scenario(browser):
    with (
        temporary_root() as root,
        serve_fixture(root, two_calendar_windows) as base,
    ):
        context = browser.new_context()
        page = context.new_page()
        errors = []
        conflicts = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on(
            "response",
            lambda response: conflicts.append(response.url) if response.status == 409 else None,
        )
        page.goto(base + PAIR_URL)
        ready(page)
        old = page.evaluate("import('/static/js/state.js').then(m => m.state.datasetEpoch)")
        assert len(old) == 64
        source = root / "data/w1/candles/CRZ6_1d.json"
        doc = json.loads(source.read_text())
        doc["rows"][0]["close"] += 0.01
        source.write_text(json.dumps(doc))
        publish_fixture_mart(root)
        page.evaluate(
            "import('/static/js/events.js').then(({ EVENTS, emit }) => emit(EVENTS.SCHEDULE, 0))"
        )
        page.wait_for_function(
            "old => import('/static/js/state.js').then(m => m.state.datasetEpoch !== old)",
            arg=old,
            timeout=10000,
        )
        ready(page)
        new = page.evaluate("import('/static/js/state.js').then(m => m.state.datasetEpoch)")
        assert len(new) == 64 and new != old
        assert conflicts
        assert not errors
        context.close()
