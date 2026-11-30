"""The picker never silently mixes proof results from two mart generations."""

import json

from _harness import PAIR_URL, expect, ready, serve_fixture, temporary_root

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
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(base + PAIR_URL)
        ready(page)
        old = page.evaluate("import('/static/js/state.js').then(m => m.state.datasetEpoch)")
        assert len(old) == 64
        source = root / "data/w1/candles/CRZ6_1d.json"
        doc = json.loads(source.read_text())
        doc["rows"][0]["close"] += 0.01
        source.write_text(json.dumps(doc))
        publish_fixture_mart(root)
        page.evaluate("document.dispatchEvent(new CustomEvent('moex:schedule', {detail: 0}))")
        expect(page.locator("#status")).to_contain_text("Данные обновились", timeout=10000)
        assert page.evaluate("payload === null")
        page.reload()
        ready(page)
        new = page.evaluate("import('/static/js/state.js').then(m => m.state.datasetEpoch)")
        assert len(new) == 64 and new != old
        assert not errors
        context.close()
