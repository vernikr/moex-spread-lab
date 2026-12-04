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
        # The trial budget is a header combobox with a fixed choice list.
        trials = page.locator("#global-optuna-trials")
        expect(trials).to_be_visible()
        assert trials.locator("option").all_text_contents() == ["80", "160", "240", "320"]
        trials.select_option("160")
        page.wait_for_function(
            'async()=> (await (await fetch("/api/settings")).json()).optuna_trials===160'
        )
        expect(trials).to_have_value("160")
        open_settings_modal(page)
        page.locator("details:has(#search-start-parameters) summary").click()
        lookback = page.locator(
            '#search-start-parameters input[data-strategy="mean_reversion"][data-parameter="lookback"][data-role="start"]'
        )
        lookback.fill("7")
        page.locator("#global-optuna-startup-trials").fill("0")
        low = page.locator(
            '#search-start-parameters input[data-strategy="mean_reversion"][data-parameter="lookback"][data-role="low"]'
        )
        high = page.locator(
            '#search-start-parameters input[data-strategy="mean_reversion"][data-parameter="lookback"][data-role="high"]'
        )
        low.fill("6")
        high.fill("30")
        page.locator("#apply-settings").click()
        expect(page.locator("#global-settings")).not_to_be_visible()
        page.wait_for_function(
            'async()=> (await (await fetch("/api/settings")).json()).optuna_trials===160'
        )
        open_settings_modal(page)
        expect(page.locator("#global-optuna-trials")).to_have_value("160")
        expect(lookback).to_have_value("7")
        expect(page.locator("#global-optuna-startup-trials")).to_have_value("0")
        expect(low).to_have_value("6")
        expect(high).to_have_value("30")
        # Domain-valid but cross-field-invalid settings must not be persisted.
        entry = page.locator(
            '#search-start-parameters input[data-strategy="mean_reversion"][data-parameter="entry_z"][data-role="start"]'
        )
        exit_ = page.locator(
            '#search-start-parameters input[data-strategy="mean_reversion"][data-parameter="exit_z"][data-role="start"]'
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
        expect(page.locator("#global-optuna-trials")).to_have_value("160")
        open_settings_modal(page)
        expect(page.locator("#global-optuna-trials")).to_have_value("160")
        expect(lookback).to_have_value("7")
        expect(page.locator("#global-optuna-startup-trials")).to_have_value("0")
        expect(low).to_have_value("6")
        expect(high).to_have_value("30")
