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


def _field(page, parameter, role):
    return page.locator(
        f'#search-start-parameters input[data-strategy="mean_reversion"]'
        f'[data-parameter="{parameter}"][data-role="{role}"]'
    )


def _fields(page):
    keys = (
        ("lookback", "start"),
        ("entry_z", "start"),
        ("exit_z", "start"),
        ("lookback", "low"),
        ("lookback", "high"),
        ("exit_z", "low"),
        ("exit_z", "high"),
    )
    return {key: _field(page, *key) for key in keys}


def _fill_signed_expanding(fields):
    for key, value in {
        ("lookback", "start"): "0",
        ("entry_z", "start"): "3",
        ("exit_z", "start"): "-2",
        ("lookback", "low"): "0",
        ("lookback", "high"): "5",
        ("exit_z", "low"): "-2",
        ("exit_z", "high"): "0",
    }.items():
        fields[key].fill(value)


def _assert_signed_expanding(fields):
    for key, value in {
        ("lookback", "start"): "0",
        ("entry_z", "start"): "3",
        ("exit_z", "start"): "-2",
        ("lookback", "low"): "0",
        ("lookback", "high"): "5",
        ("exit_z", "low"): "-2",
        ("exit_z", "high"): "0",
    }.items():
        expect(fields[key]).to_have_value(value)


def _assert_invalid_cross_field_update_is_atomic(page, fields):
    fields[("entry_z", "start")].fill("0.5")
    fields[("exit_z", "start")].fill("0.6")
    page.locator("#apply-settings").click()
    expect(page.locator("#settings-error")).to_contain_text("Порог выхода")
    assert (
        page.evaluate(
            'async()=> (await (await fetch("/api/settings")).json()).search_start_parameters.mean_reversion.entry_z'
        )
        == 3
    )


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
        fields = _fields(page)
        _fill_signed_expanding(fields)
        page.locator("#global-optuna-startup-trials").fill("0")
        page.locator("#apply-settings").click()
        expect(page.locator("#global-settings")).not_to_be_visible()
        page.wait_for_function(
            'async()=> (await (await fetch("/api/settings")).json()).optuna_trials===160'
        )
        open_settings_modal(page)
        expect(page.locator("#global-optuna-trials")).to_have_value("160")
        _assert_signed_expanding(fields)
        expect(page.locator("#global-optuna-startup-trials")).to_have_value("0")
        # Domain-valid but cross-field-invalid settings must not be persisted.
        _assert_invalid_cross_field_update_is_atomic(page, fields)
        page.locator("#cancel-settings").click()
        page.reload()
        ready(page)
        expect(page.locator("#global-optuna-trials")).to_have_value("160")
        open_settings_modal(page)
        expect(page.locator("#global-optuna-trials")).to_have_value("160")
        expect(page.locator("#global-optuna-startup-trials")).to_have_value("0")
        _assert_signed_expanding(fields)
