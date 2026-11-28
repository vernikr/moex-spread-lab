"""No dead-end states: unavailable query param, 1d->1h->1d shortfall actions, and capital change."""

from _harness import (
    expect,
    open_settings_modal,
    page_session,
    ready,
    serve_fixture,
    temporary_root,
)

from proof_fixtures import screen_failures

MESSAGE = "no-dead-end smoke passed"


def _assert_no_filenames(page):
    body_text = page.locator("body").inner_text()
    assert ".json" not in body_text, f"Technical filename leaked into UI: {body_text}"


def scenario(browser):
    with (
        temporary_root() as root,
        serve_fixture(root, screen_failures) as base_url,
        page_session(browser, f"{base_url}/?universe=pair_screen&pair=NONEXISTENT_PAIR") as page,
    ):
        # 1. Query parameter pointing at an unavailable pair never selects it or leaks .json
        ready(page)
        _assert_no_filenames(page)
        assert page.evaluate("Boolean(window.leafId)")
        assert page.evaluate("window.leaves.get(window.leafId)?.enabled === true")

        # 2. Timeframe 1d -> 1h -> 1d: shortfall banner + actions, no .json
        open_settings_modal(page)
        page.locator('#global-timeframe [role=radio][data-value="1h"]').click()
        page.locator("#apply-settings").click()
        banner = page.locator('#charts .shortfall-banner[role="status"]')
        expect(banner).to_be_visible()
        _assert_no_filenames(page)

        # "Как загрузить" modal
        banner.locator('[data-action="how-to-load"]').click()
        dlg = page.locator("#how-to-load-dialog")
        expect(dlg).to_be_visible()
        expect(dlg.locator("#how-to-load-cmd")).to_contain_text("moex-spread-lab")
        expect(dlg.locator('a[href*="data-locality.md"]')).to_be_visible()
        dlg.locator("#close-how-to-load").click()
        expect(dlg).not_to_be_visible()

        # Switch back to 1d (via button if daily history exists, else via settings)
        switch_btn = banner.locator('[data-action="switch-1d"]')
        if switch_btn.count() > 0:
            switch_btn.click()
        else:
            open_settings_modal(page)
            page.locator('#global-timeframe [role=radio][data-value="1d"]').click()
            page.locator("#apply-settings").click()
        ready(page)
        _assert_no_filenames(page)

        # 3. Capital change: refreshes catalog, no .json, never empty without actions
        open_settings_modal(page)
        # In MOEX_OFFLINE_ONLY=1 the refresh button must be disabled and reflect offline mode
        expect(page.locator("#refresh-all-data")).to_be_disabled()
        expect(page.locator("#refresh-data-status")).to_contain_text("MOEX_OFFLINE_ONLY=1")
        page.locator("#global-capital").fill("45000")
        page.locator("#apply-settings").click()
        page.wait_for_function("() => window.payload?.evaluation.initial_capital_rub === 45000")
        ready(page)
        _assert_no_filenames(page)


if __name__ == "__main__":
    from _harness import standalone

    standalone(scenario)
