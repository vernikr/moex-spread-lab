"""Invalid drafts do not erase same-window charts or block automatic search."""

from _harness import CAL_URL, expect, page_session, post, ready, serve_fixture, temporary_root

from proof_fixtures import two_calendar_windows

MESSAGE = "parameter feedback and zero-trade charts smoke passed"


def scenario(browser):
    with (
        temporary_root() as root,
        serve_fixture(root, two_calendar_windows) as url,
        page_session(browser, url, CAL_URL.replace("SRH3%2FSRM3", "SRM3%2FSRU3")) as page,
    ):
        ready(page)
        assert page.evaluate("payload.trades.length") == 0
        expect(page.locator("#charts-empty")).to_have_count(0)
        assert page.locator("#charts canvas").count() > 0
        run = page.evaluate("payload.run_id")
        entry = page.locator('#focus-editor input[data-axis="entry_z"]')
        exit_ = page.locator('#focus-editor input[data-axis="exit_z"]')
        entry.fill("0.5")
        exit_.fill("0.6")
        expect(page.locator("#parameter-error")).to_contain_text("Порог выхода")
        exit_.press("Enter")
        expect(page.locator("#chart-scope")).to_contain_text("Последний корректный расчёт")
        expect(page.locator("#charts-empty")).to_have_count(0)
        assert page.evaluate("payload.run_id") == run
        expect(page.locator("#status")).not_to_contain_text("Порог выхода")
        # Observe an actual optimize POST, not merely an enabled button.
        page.route(
            "**/api/proof/optimize",
            lambda route: route.fulfill(
                status=200,
                content_type="application/json",
                body='{"status":"no_admissible_candidate","reason":"test search reached"}',
            ),
        )
        with post(page, "optimize"):
            page.locator("#auto-tune").click()
        entry.fill("999")
        expect(page.locator("#parameter-error")).to_contain_text("диапазон")
        entry.fill("2")
        exit_.fill("-0.1")
        expect(page.locator("#parameter-error")).to_have_text("")
        window = page.locator('#focus-editor input[data-axis="window"]')
        window.fill("0")
        expect(page.locator("#parameter-error")).to_have_text("")
        window.fill("1")
        expect(page.locator("#parameter-error")).to_contain_text("0 или не менее 2")
        window.fill("20")
        expect(page.locator("#parameter-error")).to_have_text("")
        # Cohort feedback belongs under the cohort inputs, and search still posts.
        page.locator("#all-windows").check()
        page.locator("#group-entry_z").fill("0.5")
        page.locator("#group-exit_z").fill("0.6")
        expect(page.locator("#group-parameter-error")).to_contain_text("Порог выхода")
        expect(page.locator("#parameter-error")).to_be_hidden()
        with post(page, "optimize"):
            page.locator("#auto-tune").click()
        page.locator("#group-exit_z").fill("0.1")
        expect(page.locator("#group-parameter-error")).to_have_text("")
