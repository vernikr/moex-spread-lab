"""No dead-end states: unavailable query param, 1d->1h->1d shortfall actions, and capital change."""

import json

from _harness import (
    expect,
    expect_api_json,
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


def _without_snapshot_prices(root):
    screen_failures(root)
    for name in ("current-intake.json", "historical-contracts.json"):
        path = root / "data/w1" / name
        if path.exists():
            payload = json.loads(path.read_text())
            for row in payload["instruments"]:
                row["settlement"] = None
            path.write_text(json.dumps(payload))


def _set_header_capital(page):
    with expect_api_json(page, "/api/settings"):
        page.locator("#global-capital").fill("45000")
        page.locator("#global-capital").press("Tab")
    page.wait_for_function("() => window.payload?.evaluation.initial_capital_rub === 45000")


def _assert_search_feedback(page):
    button = page.locator("#auto-tune")
    expect(button).to_have_text("Подобрать стратегию и параметры")
    page.evaluate(r"""() => {
      const original = window.fetch;
      window.fetch = (url, options) => {
        if (!String(url).endsWith('/api/proof/optimize')) return original(url, options);
        window.fetch = original;
        window.searchSignal = options.signal;
        const stream = new ReadableStream({start(controller) {
          window.sendTrial = label => controller.enqueue(new TextEncoder().encode(
            JSON.stringify({type:'progress', stage:'search', percent:61, label}) + '\n'));
          options.signal.addEventListener('abort', () => controller.error(options.signal.reason));
        }});
        return new Response(stream, {headers:{'Content-Type':'application/x-ndjson'}});
      };
    }""")
    button.click()
    expect(button).to_have_attribute("aria-busy", "true")
    pill = page.locator("#progress-pill")
    expect(pill).to_contain_text("Подготовка к подбору")
    expect(page.locator("#tune-state")).to_be_hidden()
    label = "Rustuna (возврат к среднему, 1/1): испытание 103/160"
    page.evaluate("label => window.sendTrial(label)", label)
    expect(pill).to_have_text(f"{label} · 61%")
    expect(page.locator("#tune-state")).to_be_hidden()
    viewport = page.viewport_size
    for width in (1440, 1152, 960, 768, 390, 320):
        page.set_viewport_size({**viewport, "width": width})
        assert pill.evaluate("""n => {
          const r = n.getBoundingClientRect();
          const header = n.closest('header');
          return r.width > 0 && r.left >= 0 && r.right <= innerWidth &&
            n.scrollWidth <= n.clientWidth && n.scrollHeight <= n.clientHeight &&
            header.scrollWidth <= header.clientWidth;
        }"""), width
    page.set_viewport_size(viewport)
    page.keyboard.press("Escape")
    assert page.evaluate("window.searchSignal.aborted")
    expect(page.locator("#tune-state")).to_contain_text("остановлен")
    expect(button).to_have_text("Подобрать стратегию и параметры")


def scenario(browser):
    with (
        temporary_root() as root,
        serve_fixture(root, _without_snapshot_prices) as base_url,
        page_session(browser, f"{base_url}/?universe=pair_screen&pair=NONEXISTENT_PAIR") as page,
    ):
        # 1. Query parameter pointing at an unavailable pair never selects it or leaks .json
        ready(page)
        _assert_no_filenames(page)
        assert page.evaluate("Boolean(window.leafId)")
        assert page.evaluate("window.leaves.get(window.leafId)?.enabled === true")

        expect(page.locator("#window-list [data-gate]")).to_have_count(0)
        expect(page.locator("#pair-hint")).not_to_contain_text("маржа")
        assert page.evaluate("""async () => {
          const m = await import('/static/js/data-reasons.js');
          return !Object.hasOwn(m.REASON_DICTIONARY, 'thin_leg') &&
            m.shortReason({proof_strategies: {mean_reversion: true},
              data_diagnostics: {code: 'no_local_file'}}, 'mean_reversion') ===
              m.REASON_DICTIONARY.no_local_file.short;
        }""")

        # Current selections suppress hover targets without disabling their checkboxes.
        current = page.locator(".picker-row.current").first
        assert current.evaluate("el => getComputedStyle(el).pointerEvents") == "none"
        assert (
            current.locator(".pick-check").evaluate("el => getComputedStyle(el).pointerEvents")
            == "auto"
        )
        assert page.locator('[title=""], th[scope=""]').count() == 0
        assert page.locator("#global-timeframe [role=radio][title]").count() == 0

        _assert_search_feedback(page)

        # 2. Timeframe 1d -> 1h -> 1d: shortfall banner + actions, no .json
        # The interval is a header control and persists on click.
        page.locator('#global-timeframe [role=radio][data-value="1h"]').click()
        page.wait_for_function(
            'async()=> (await (await fetch("/api/settings")).json()).timeframe==="1h"'
        )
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

        # Switch back to 1d (via button if daily history exists, else via the header)
        switch_btn = banner.locator('[data-action="switch-1d"]')
        if switch_btn.count() > 0:
            switch_btn.click()
        else:
            page.locator('#global-timeframe [role=radio][data-value="1d"]').click()
            page.wait_for_function(
                'async()=> (await (await fetch("/api/settings")).json()).timeframe==="1d"'
            )
        ready(page)
        _assert_no_filenames(page)

        # 3. Capital change: refreshes catalog, no .json, never empty without actions
        _set_header_capital(page)
        open_settings_modal(page)
        # In MOEX_OFFLINE_ONLY=1 the refresh button must be disabled and reflect offline mode
        expect(page.locator("#refresh-all-data")).to_be_disabled()
        expect(page.locator("#refresh-data-status")).to_contain_text(
            "Обновление отключено: офлайн-режим"
        )
        page.locator("#apply-settings").click()
        page.wait_for_function("() => window.payload?.evaluation.initial_capital_rub === 45000")
        ready(page)
        _assert_no_filenames(page)
        _assert_refresh_outcomes(page)


def _assert_refresh_outcomes(page):
    report = {
        "status": "failed",
        "applied": False,
        "message": "Не удалось получить все обязательные данные. Сохранённые данные не изменены",
        "last_successful_check": "2026-11-28T18:00:00Z",
        "segments": [
            {"id": "TEST/FAR|1h", "obtained": False, "reason_code": "retryable"},
            {
                "id": "contract:CRH5",
                "obtained": True,
                "reason_code": "current_contract_tick_fallback",
                "donor_secid": "CRZ6",
            },
            {"id": "contract:UNKNOWN", "obtained": False, "reason_code": "contract_terms_missing"},
        ],
    }
    info = {
        "offline_only": False,
        "running": False,
        "last_report": report,
        "coverage": {"pairs_ready": 1, "pairs_total": 2, "h1_till": "2026-06-02"},
    }
    pending = []
    page.route("**/api/data/refresh/status", lambda route: pending.append(route))
    open_settings_modal(page)
    expect(page.locator("#refresh-all-data")).to_be_disabled()
    expect(page.locator("#refresh-data-status")).to_contain_text("Проверка состояния")
    page.wait_for_function("() => document.querySelector('#refresh-all-data').disabled")
    assert pending
    pending.pop().fulfill(json=info)
    page.unroute("**/api/data/refresh/status")
    page.route("**/api/data/refresh/status", lambda route: route.fulfill(json=info))
    expect(page.locator("#refresh-all-data")).to_be_enabled()
    expect(page.locator("#refresh-all-data")).to_have_text("Обновить все данные")
    expect(page.locator("#retry-missing-data")).to_be_enabled()
    expect(page.locator("#retry-missing-data")).to_contain_text("(2)")
    expect(page.locator("#refresh-data-resume")).to_contain_text("всего обязательного набора")
    expect(page.locator("#refresh-data-checked")).to_contain_text("Последняя успешная проверка")
    expect(page.locator("#refresh-data-coverage")).to_contain_text("1 из 2")
    page.locator("#refresh-data-report summary").click()
    expect(page.locator("#refresh-data-details")).to_contain_text(
        "Автоматические повторы исчерпаны"
    )
    expect(page.locator("#refresh-data-details")).to_contain_text(
        "Исторический шаг цены не подтверждён"
    )
    expect(page.locator("#refresh-data-details")).to_contain_text("CRZ6")
    expect(page.locator("#refresh-data-details")).to_contain_text(
        "ГО обязательно рассчитывается выбранным методом"
    )
    _assert_no_filenames(page)
    noop = {"status": "unchanged", "applied": False, "message": "Проверено. Новых данных нет"}

    def respond(route):
        expect(page.locator("#refresh-all-data")).to_be_disabled()
        expect(page.locator("#retry-missing-data")).to_be_disabled()
        expect(page.locator("#cancel-refresh-data")).to_be_visible()
        info["last_report"] = {**noop, "last_successful_check": "2026-11-29T01:00:00Z"}
        info["coverage"]["pairs_ready"] = 2
        route.fulfill(
            content_type="application/x-ndjson",
            body=json.dumps({"type": "result", "data": noop}) + "\n",
        )

    page.route("**/api/data/refresh", respond)
    page.locator("#retry-missing-data").click()
    expect(page.locator("#refresh-data-status")).to_have_text("Проверено. Новых данных нет")
    expect(page.locator("#refresh-data-report")).not_to_be_visible()
    expect(page.locator("#refresh-all-data")).to_be_enabled()
    expect(page.locator("#retry-missing-data")).not_to_be_visible()
    expect(page.locator("#refresh-data-resume")).not_to_be_visible()
    page.locator("#cancel-settings").click()
    expect(page.locator("#refresh-data-coverage")).to_contain_text("2 из 2")
    info["last_report"] = report
    _assert_retry_guards(page, info)


def _assert_retry_guards(page, info):
    for key in ("offline_only", "running"):
        info[key] = True
        open_settings_modal(page)
        expect(page.locator("#retry-missing-data")).to_be_visible()
        expect(page.locator("#retry-missing-data")).to_be_disabled()
        expect(page.locator("#refresh-all-data")).to_be_disabled()
        page.locator("#cancel-settings").click()
        info[key] = False
    open_settings_modal(page)
    expect(page.locator("#retry-missing-data")).to_be_enabled()
    page.route(
        "**/api/data/refresh",
        lambda route: route.fulfill(
            content_type="application/x-ndjson",
            body=json.dumps({"type": "error", "error": "simulated transport interruption"}) + "\n",
        ),
    )
    page.locator("#retry-missing-data").click()
    expect(page.locator("#refresh-data-status")).to_contain_text("Не удалось завершить запрос")
    expect(page.locator("#retry-missing-data")).to_be_enabled()
    expect(page.locator("#refresh-all-data")).to_be_enabled()
    page.evaluate("""() => {
      window.savedRefreshFetch = window.fetch;
      window.fetch = (path, options) => path === '/api/data/refresh'
        ? new Promise((resolve, reject) => options.signal.addEventListener('abort',
            () => reject(new DOMException('Cancelled', 'AbortError'))))
        : window.savedRefreshFetch(path, options);
    }""")
    page.locator("#retry-missing-data").click()
    expect(page.locator("#retry-missing-data")).to_be_disabled()
    page.locator("#cancel-refresh-data").click()
    expect(page.locator("#refresh-data-status")).to_contain_text("Запрошена отмена")
    expect(page.locator("#retry-missing-data")).to_be_enabled()
    page.evaluate(
        "() => { window.fetch = window.savedRefreshFetch; delete window.savedRefreshFetch; }"
    )
    page.locator("#cancel-settings").click()


if __name__ == "__main__":
    from _harness import standalone

    standalone(scenario)
