"""Global preferences, validation split, automatic sizing and retired-screen migration.

One tab only. Several open tabs are an accepted assumption, not a tested case: a
tab that has gone stale is refreshed with a reload, which this test covers.
"""

import json

from _harness import (
    CAL_URL,
    PAIR_URL,
    apply_settings,
    edit_parameters,
    expect,
    expect_api_json,
    hold_response,
    open_settings_modal,
    page_session,
    ready,
    release_response,
    serve_fixture,
    table_matches_chart,
    temporary_root,
)

from proof_fixtures import screen_failures, two_calendar_windows


def validate_dialog(page):
    original = page.evaluate("payload.run_id")
    capital = page.locator("#global-capital")
    expect(capital).to_be_visible()
    expect(capital).to_have_value("30000")
    assert capital.evaluate("n=>!n.closest('#global-settings')")
    for value in ("0", "-1", "0.001", "1000000001"):
        capital.fill(value)
        assert not capital.evaluate("n=>n.validity.valid")
    capital.fill("30000")
    expect(page.locator("#open-settings")).to_have_text("Настройки")
    dialog = open_settings_modal(page)
    defaults = {
        "validation-percent": "0",
        "global-slippage": "1",
        "global-seed": "0",
    }
    for name, value in defaults.items():
        expect(page.locator("#" + name)).to_have_value(value)
    expect(page.locator("#global-fill")).to_have_value("reference_same_bar")
    expect(page.locator("#global-margin-method")).to_have_value("constant_10pct_larger_leg")
    expect(page.locator("#global-margin-method option")).to_have_count(1)
    expect(page.locator("#margin-help")).to_contain_text("Не фактическое ГО ВТБ")
    # The bar interval is a header control, not a dialog field.
    expect(page.locator('#global-timeframe[role="radiogroup"]')).to_be_visible()
    expect(page.locator('#global-timeframe [role=radio][data-value="1d"]')).to_have_attribute(
        "aria-checked", "true"
    )
    assert page.locator("#global-timeframe").evaluate("n=>!n.closest('#global-settings')")
    assert page.locator("#global-timeframe [role=radio]").all_text_contents() == ["1Ч", "1Д"]
    widths = page.locator("#global-timeframe").evaluate("""group => {
      const children = [...group.childNodes];
      const loaded = group.getBoundingClientRect().width;
      group.replaceChildren();
      const empty = group.getBoundingClientRect().width;
      group.replaceChildren(...children);
      return [empty, loaded, group.getBoundingClientRect().width];
    }""")
    assert widths[0] == widths[1] == widths[2] and widths[0] > 0
    assert (
        dialog.locator(".settings-footer").evaluate("n=>getComputedStyle(n).position") == "sticky"
    )
    page.mouse.click(5, 5)
    expect(dialog).not_to_be_visible()
    open_settings_modal(page)
    for name, invalid in {
        "validation-percent": ("51", "-1"),
        "global-slippage": ("-1",),
        "global-seed": ("-1", "2147483648", "1.5"),
    }.items():
        control = page.locator("#" + name)
        for value in invalid:
            control.fill(value)
            assert not control.evaluate("n=>n.validity.valid")
        page.locator("#apply-settings").click()
        expect(dialog).to_be_visible()
        control.fill(defaults[name])
    page.keyboard.press("Escape")
    expect(dialog).not_to_be_visible()
    assert page.evaluate("payload.run_id") == original


def capital_ready(page, amount):
    page.wait_for_function("n=>payload?.evaluation.initial_capital_rub===n", arg=amount)
    ready(page)
    table_matches_chart(page)


def assert_period_order(page):
    metrics = page.locator("#period-result .result-head > span")
    expect(metrics).to_have_count(3)
    expect(metrics).to_contain_text(["Годовых сверх LQDT:", "Нетто", "Сверх LQDT (счёт)"])
    expect(metrics.locator("b")).to_have_count(3)
    assert "Вычитается годовая доходность LQDT" in metrics.first.get_attribute("title")


def assert_rate_style(page):
    cases = page.evaluate("""() => {
      const e = payload.evaluation;
      const original = e.result;
      try {
        return [-26.45, 42.17, 0, null].map(value => {
          e.result = {...original, annualized_excess_pp: value};
          renderPeriodResult();
          const rate = document.querySelector('#period-result .result-head span b');
          return [rate.textContent, rate.className];
        });
      } finally {
        e.result = original;
        renderPeriodResult();
      }
    }""")
    assert cases == [
        ["-26,45 п.п./год", "neg"],
        ["+42,17 п.п./год", "pos"],
        ["0,00 п.п./год", ""],
        ["нет оценки", ""],
    ]


def run_preferences(page, url):
    requests = []
    page.context.on(
        "request",
        lambda r: (
            requests.append(r.post_data_json) if "/api/proof/" in r.url and r.post_data else None
        ),
    )
    validate_dialog(page)
    assert_period_order(page)
    assert_rate_style(page)
    edit_parameters(page, entry=0.8, exit=0.1, lookback=6)
    size_before = page.evaluate("payload.trades[0].quantity")
    apply_settings(page, global_capital=12000)
    capital_ready(page, 12000)
    original = page.evaluate("payload.run_id")
    hold_response(page, "/api/proof/catalog")
    saved = apply_settings(
        page,
        rerun=False,
        global_slippage=2.5,
        global_seed=41,
        validation_percent=25,
        global_fill="next_close",
    )
    assert saved["margin_method"] == "constant_10pct_larger_leg"
    assert {
        k: saved[k]
        for k in ("initial_capital_rub", "slippage_ticks", "random_seed", "validation_percent")
    } == {
        "initial_capital_rub": 12000,
        "slippage_ticks": 2.5,
        "random_seed": 41,
        "validation_percent": 25,
    }
    open_settings_modal(page)
    expect(page.locator("#apply-settings")).to_be_enabled()
    page.keyboard.press("Escape")
    expect(page.locator("#global-settings")).not_to_be_visible()
    # The saved settings do not change the shown result until the held refresh is released.
    assert page.evaluate("payload.run_id") == original
    page.wait_for_function("() => typeof window.releaseSmokeResponse==='function'")
    release_response(page)
    capital_ready(page, 12000)
    ready(page, "validation")
    assert_period_order(page)
    assert page.evaluate("payload.trades[0].quantity") < size_before
    assert page.evaluate("payload.sizing.initial_capital_rub") == 12000
    assert page.evaluate("payload.selection.slippage_ticks") == 2.5
    expect(page.locator("#window-list [data-gate]")).to_have_count(0)
    expect(page.locator("#global-capital")).to_have_value("12000")
    assert page.evaluate("payload.selection.sizing") == "max_affordable"
    expect(
        page.locator(
            "#quantity,#cquantity,#slippage,#cslippage,#group-quantity,#group-slippage_ticks"
        )
    ).to_have_count(0)
    expect(
        page.locator(
            "#col-norm input[data-axis=quantity],#col-norm input[data-axis=slippage_ticks]"
        )
    ).to_have_count(0)
    verify_preferences(page, original, requests)


def verify_preferences(page, original, requests):
    assert page.evaluate("payload.run_id") != original
    expect(page.locator("#lookback")).to_have_value("6")
    # A pair trade has two legs and pays slippage on each (costs.py); a native calendar spread
    # pays it once, so the calendar case is no longer checked here.
    for trade in page.evaluate("payload.trades"):
        assert trade["entry"]["costs"]["slippage"] == 2 * 2.5 * trade["quantity"]
    expect(page.locator("#charts .validation-line")).to_be_visible()
    expect(page.locator("#chart-scope")).to_contain_text("пунктир")
    page.locator("#tab-table").click()
    expect(page.locator("tr.validation-start")).to_contain_text(
        page.evaluate("payload.evaluation.periods.validation[0]")
    )
    expect(page.locator("tr[data-period=validation]")).to_have_count(13)
    expect(page.locator("tr[data-period=training]")).to_have_count(42)
    page.locator('[data-leaf="pair_screen||CNYRUBF/CRZ6"] input').check()
    page.locator('[data-branch="calendar_native|SR"] input').check()
    # A capital change must reach the peer rows of the window table as well.
    apply_settings(page, global_capital=60000)
    capital_ready(page, 60000)
    assert page.evaluate(
        "[...windowReadings.values()].every(r=>!r.evaluation||r.evaluation.initial_capital_rub===60000)"
    )
    assert page.evaluate("checked.size") == 3
    expect(page.locator("#window-list [data-gate]")).to_have_count(0)
    # Reload is the stand-in for a stale tab: saved settings must come back from the server.
    page.reload()
    capital_ready(page, 60000)
    open_settings_modal(page)
    expect(page.locator("#global-slippage")).to_have_value("2.5")
    expect(page.locator("#global-seed")).to_have_value("41")
    expect(page.locator("#apply-settings")).to_be_enabled()
    page.keyboard.press("Escape")
    for share in (50, 0.5, 0):
        saved = apply_settings(
            page,
            validation_percent=share,
            global_fill="reference_same_bar",
            global_seed=41 if share else 0,
        )
        page.wait_for_function("v=>payload.evaluation.validation_percent===v", arg=share)
        ready(page, "validation" if share else "training")
        if share == 50:
            expect(page.locator("#period-result")).to_contain_text("Проверка 50%")
    expect(page.locator(".validation-line,tr.validation-start")).to_have_count(0)
    assert saved["random_seed"] == 0
    expect(page.locator("#open-settings")).to_have_text("Настройки")
    bodies = [body for request in requests for body in request.get("requests", [request])]
    assert bodies and all(
        r["sizing"] == "max_affordable" and not ({"quantity", "slippage_ticks"} & r.keys())
        for r in bodies
    )


def edit_period(page, share):
    with expect_api_json(page, "/api/proof/plateau") as profile:
        saved = apply_settings(page, rerun=False, validation_percent=share)
    assert saved["validation_percent"] == share
    assert not {"allow_failed_volume", "allow_failed_capital"}.intersection(saved)
    assert page.evaluate("checked.size") == 2
    assert profile["data"]["status"] == "measured"
    return profile["data"]


def run_screens(page, url):
    page.goto(url + CAL_URL)
    ready(page)
    assert page.evaluate("!('failed_screens' in payload.evaluation)")
    assert page.evaluate(
        "!('passes_capital_screen' in payload.window) && !('tradable_every_day' in payload.window)"
    )
    expect(page.locator("#flags")).not_to_contain_text("Скрининг капитала")
    expect(page.locator("#flags")).not_to_contain_text("Ликвидность")
    open_settings_modal(page)
    expect(page.locator("#allow-failed-volume,#allow-failed-capital")).to_have_count(0)
    page.keyboard.press("Escape")
    # The pair leaf lives on the pair route, so return there for the selection steps.
    page.goto(url + PAIR_URL)
    ready(page)
    page.locator('[data-leaf="pair_screen||CNYRUBF/CRZ6"] input').check()
    with expect_api_json(page, "/api/proof/plateau") as combined:
        page.locator('[data-branch="calendar_native|SR"] input').check()
    assert combined["data"]["status"] == "measured"
    assert edit_period(page, 25).get("excluded", []) == []
    expect(page.locator("#group-profile-state")).not_to_contain_text("из 2")
    assert edit_period(page, 0).get("excluded", []) == []
    expect(page.locator("#charts-empty")).to_have_count(0)
    expect(page.locator("#window-list [data-gate]")).to_have_count(0)
    # Reload stands in for a stale tab: the migrated settings must come back from the server.
    page.reload()
    ready(page)
    # A reload clears the cohort selection, so the two members are checked again.
    page.locator('[data-leaf="pair_screen||CNYRUBF/CRZ6"] input').check()
    page.locator('[data-branch="calendar_native|SR"] input').check()
    ready(page)
    open_settings_modal(page)
    expect(page.locator("#allow-failed-volume,#allow-failed-capital")).to_have_count(0)
    page.keyboard.press("Escape")
    assert edit_period(page, 25).get("excluded", []) == []
    expect(page.locator("#group-profile-state")).not_to_contain_text("из 2")
    assert not {"allow_failed_volume", "allow_failed_capital"}.intersection(
        page.evaluate("payload.evaluation")
    )
    ready(page, "validation")


def legacy_screen_settings(root):
    screen_failures(root)
    path = root / "data/analytics/research-settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "schema": "research-settings.v1",
                "validation_percent": 0,
                "allow_failed_volume": False,
                "allow_failed_capital": False,
            }
        )
    )


def scenario(browser):
    with temporary_root() as root:
        for name, builder, run in (
            ("settings", two_calendar_windows, run_preferences),
            ("screens", legacy_screen_settings, run_screens),
        ):
            workspace = root / name
            workspace.mkdir()
            with serve_fixture(workspace, builder) as url, page_session(browser, url) as page:
                run(page, url)


if __name__ == "__main__":
    from _harness import standalone

    standalone(scenario)
