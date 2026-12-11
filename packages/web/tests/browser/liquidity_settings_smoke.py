"""Liquid sub-period settings: dialog controls, cap-coupling help and persistence (#602)."""

from _harness import (
    apply_settings,
    expect,
    open_settings_modal,
    page_session,
    ready,
    serve_fixture,
    standalone,
    temporary_root,
)

from proof_fixtures import fixture as pair_fixture


def dialog_controls(page):
    dialog = open_settings_modal(page)
    expect(page.locator("#global-liquidity-period")).to_have_value("full")
    expect(page.locator("#global-liquidity-period option")).to_have_count(3)
    expect(page.locator("#global-liquidity-timeframe")).to_have_value("global")
    expect(page.locator("#global-liquidity-timeframe option")).to_have_count(3)
    # The cap coupling is documented where the cap is set and where the period is chosen.
    expect(page.locator("#volume-cap-help")).to_contain_text("r_min = 100 / лимит")
    expect(page.locator("#liquidity-period-help")).to_contain_text("r_min = 100 / лимит")
    expect(page.locator("#liquidity-period-help")).to_contain_text("недоступно")
    page.keyboard.press("Escape")
    expect(dialog).not_to_be_visible()


def persisted(page):
    saved = apply_settings(
        page,
        rerun=False,
        global_liquidity_period="kadane_log",
        global_liquidity_timeframe="1d",
    )
    assert saved["liquidity_period"] == "kadane_log", saved
    assert saved["liquidity_timeframe"] == "1d", saved
    stored = page.evaluate("fetch('/api/settings').then(r => r.json())")
    assert stored["liquidity_period"] == "kadane_log", stored
    assert stored["liquidity_timeframe"] == "1d", stored
    open_settings_modal(page)
    expect(page.locator("#global-liquidity-period")).to_have_value("kadane_log")
    expect(page.locator("#global-liquidity-timeframe")).to_have_value("1d")
    page.keyboard.press("Escape")
    # The fixture has too little history for a warmup, so the liquid run is unavailable and the
    # result is cleared (never a silent fall back). Restore the default to read the labels.
    apply_settings(page, global_liquidity_period="full", global_liquidity_timeframe="global")


def labels_name_the_liquid_window(page):
    """Render the evidence block with a liquid provenance on the live page and read the label."""
    page.evaluate(
        """async () => {
          const {state} = await import('/static/js/state.js');
          const ledger = await import('/static/js/ledger.js');
          const w = state.payload.window;
          state.payload.provenance = {
            ...(state.payload.provenance || {}),
            liquid_window: {period: 'kadane_log', first_session: w.from, last_session: w.to,
              first_index: 0, last_index: 1},
          };
          ledger.renderEvidence();
        }"""
    )
    expect(page.locator("#ev-period")).to_contain_text(
        "Ликвидный подпериод [L,R] (Kadane · логарифм)"
    )
    expect(page.locator("#ev-period")).not_to_contain_text("Вся история")


def scenario(browser):
    with (
        temporary_root() as root,
        serve_fixture(root, pair_fixture) as url,
        page_session(browser, url) as page,
    ):
        ready(page)
        dialog_controls(page)
        persisted(page)
        labels_name_the_liquid_window(page)


if __name__ == "__main__":
    standalone(scenario)
