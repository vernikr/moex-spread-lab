"""Settings submit cancels a running search, drops its late result and refreshes the catalog (#602 gap)."""

from _harness import (
    apply_settings,
    expect,
    expect_api_json,
    hold_response,
    open_settings_modal,
    page_session,
    post,
    ready,
    release_response,
    serve_fixture,
    standalone,
    temporary_root,
    ui_only_trials,
)

from proof_fixtures import fixture as pair_fixture


def search_state(page):
    return page.evaluate(
        """async () => {
          const {state} = await import('/static/js/state.js');
          return {tuning: state.tuning, controller: state.searchController !== null};
        }"""
    )


def submit_cancels_running_search(page):
    hold_response(page, "/optimize")
    with post(page, "optimize"):
        page.locator("#auto-tune").click()
    page.wait_for_function("() => typeof window.releaseSmokeResponse === 'function'")
    assert search_state(page) == {"tuning": True, "controller": True}, search_state(page)
    expect(page.locator("#tune-label")).to_contain_text("Подбор")
    expect(page.locator("#tune-state")).to_be_hidden()

    # Submitting the dialog while the search is still held must cancel it at once.
    apply_settings(page, rerun=False, validation_percent=20)
    assert search_state(page) == {"tuning": False, "controller": False}, search_state(page)
    expect(page.locator("#auto-tune")).to_have_text("Подобрать стратегию и параметры")

    # The previous result can still look idle while the catalog is refreshing.
    release_response(page)
    expect(page.locator("#period-result")).to_contain_text("Проверка 20%")
    ready(page, "validation")
    assert search_state(page) == {"tuning": False, "controller": False}, search_state(page)
    expect(page.locator("#batch-result")).to_be_hidden()
    expect(page.locator("#auto-tune")).to_have_text("Подобрать стратегию и параметры")
    expect(page.locator("#validation-percent")).to_have_value("20")


def apply_without_changes_keeps_result(page):
    # Apply with nothing edited closes the dialog without saving, recomputing or touching the result.
    original = page.evaluate("payload.run_id")
    dialog = open_settings_modal(page)
    sent = []

    def record(request):
        if "/api/" in request.url:
            sent.append(request.url)

    page.on("request", record)
    try:
        page.locator("#apply-settings").click()
        expect(dialog).to_be_hidden()
        page.wait_for_timeout(1500)
    finally:
        page.remove_listener("request", record)
    assert not [url for url in sent if "/api/settings" in url or "/api/proof/" in url], sent
    assert page.evaluate("payload.run_id") == original
    ready(page)


def submit_refreshes_catalog_and_reruns(page):
    # A committed dialog saves, refreshes the catalog and then runs the current request again.
    with expect_api_json(page, "/api/proof/catalog"):
        apply_settings(page, validation_percent=25)
    expect(page.locator("#validation-percent")).to_have_value("25")
    assert page.evaluate("payload.evaluation.effective_validation_percent") is not None


def scenario(browser):
    with (
        ui_only_trials(),
        temporary_root() as root,
        serve_fixture(root, pair_fixture) as url,
        page_session(browser, url) as page,
    ):
        submit_cancels_running_search(page)
        apply_without_changes_keeps_result(page)
        submit_refreshes_catalog_and_reruns(page)


if __name__ == "__main__":
    standalone(scenario)
