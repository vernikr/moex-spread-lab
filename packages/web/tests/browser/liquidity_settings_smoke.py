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
    """The window flag is the only date range in the summary, even on a narrow chart."""
    page.set_viewport_size({"width": 960, "height": 900})
    page.locator("#toggle-summary").click()
    expect(page.locator("#download-csv")).to_be_visible()
    evidence = page.locator("#evidence")
    flag = page.locator("#flags .flag").first
    expect(evidence).not_to_contain_text("Вся история:")
    expect(flag).to_contain_text("Вся история:")
    for period, variant in (("kadane_log", "логарифм"), ("kadane_discrete", "знаки")):
        dates = page.evaluate(
            """async period => {
              const ledger = await import('/static/js/ledger.js');
              const rows = payload.series;
              const first = rows[1].date, last = rows.at(-2).date;
              payload.provenance.liquid_window = {
                period, first_session: first, last_session: last,
                first_index: 1, last_index: rows.length - 2,
              };
              ledger.renderEvidence();
              ledger.renderSummary();
              return `${first} → ${last}`;
            }""",
            period,
        )
        label = f"Ликвидный подпериод [L,R] (Kadane · {variant}): {dates}"
        expect(evidence).not_to_contain_text("Ликвидный подпериод")
        expect(flag).to_contain_text(label)
        expect(flag).to_be_visible()
        assert page.locator("#flags").evaluate("n => n.scrollWidth <= n.clientWidth")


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
