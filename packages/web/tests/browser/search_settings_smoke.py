"""Starting constants and trial budget are real persistent settings, not editor state."""

from _harness import (
    expect,
    open_settings_modal,
    page_session,
    ready,
    serve_fixture,
    temporary_root,
)

from proof_fixtures import screen_failures

MESSAGE = "search settings persistence smoke passed"


def scenario(browser):
    with (
        temporary_root() as root,
        serve_fixture(root, screen_failures) as url,
        page_session(browser, url + "/?universe=pair_screen") as page,
    ):
        ready(page)
        open_settings_modal(page)
        page.locator("#global-optuna-trials").fill("3")
        page.locator("details:has(#search-start-parameters) summary").click()
        lookback = page.locator(
            '#search-start-parameters input[data-strategy="mean_reversion"][data-parameter="lookback"]'
        )
        lookback.fill("7")
        page.locator("#apply-settings").click()
        expect(page.locator("#global-settings")).not_to_be_visible()
        page.wait_for_function(
            'async()=> (await (await fetch("/api/settings")).json()).optuna_trials===3'
        )
        open_settings_modal(page)
        expect(page.locator("#global-optuna-trials")).to_have_value("3")
        expect(lookback).to_have_value("7")
        # Domain-valid but cross-field-invalid settings must not be persisted.
        entry = page.locator(
            '#search-start-parameters input[data-strategy="mean_reversion"][data-parameter="entry_z"]'
        )
        exit_ = page.locator(
            '#search-start-parameters input[data-strategy="mean_reversion"][data-parameter="exit_z"]'
        )
        entry.fill("0.5")
        exit_.fill("0.6")
        page.locator("#apply-settings").click()
        expect(page.locator("#settings-error")).to_contain_text("Порог выхода")
        assert (
            page.evaluate(
                'async()=> (await (await fetch("/api/settings")).json()).search_start_parameters.mean_reversion.entry_z'
            )
            == 2
        )
        page.locator("#cancel-settings").click()
        page.reload()
        ready(page)
        open_settings_modal(page)
        expect(page.locator("#global-optuna-trials")).to_have_value("3")
        expect(lookback).to_have_value("7")
