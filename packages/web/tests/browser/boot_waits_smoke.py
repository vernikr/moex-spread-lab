"""Bootstrap is a single generation-bound request and shows honest progress."""

from _harness import expect, serve_fixture, temporary_root

from proof_fixtures import screen_failures

MESSAGE = "boot waits smoke passed"


def scenario(browser):
    with temporary_root() as root, serve_fixture(root, screen_failures) as base:
        context = browser.new_context()
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        bootstrap = []
        requests = []
        page.on("request", lambda request: requests.append(request.url))
        page.route("**/api/bootstrap", lambda route: bootstrap.append(route))
        try:
            page.goto(base, wait_until="domcontentloaded")
            page.wait_for_function(
                "() => document.querySelector('#progress-pill')?.textContent.includes('Загрузка')"
            )
            expect(page.locator("#progress-pill")).to_contain_text("Загрузка каталога и настроек")
            assert "%" not in page.locator("#progress-pill").inner_text()
            assert page.locator("#render-progress").get_attribute("aria-valuenow") is None
            assert len(bootstrap) == 1
            route = bootstrap.pop()
            route.fulfill(response=route.fetch())
            expect(page.locator("#open-settings")).to_be_enabled()
            page.wait_for_function("() => Boolean(window.leaves?.size)")
            assert page.evaluate("performance.getEntriesByName('boot:/api/bootstrap').length") == 1
            assert not any(
                url.endswith(
                    (
                        "/api/settings",
                        "/api/proof/catalog",
                        "/api/strategies",
                        "/api/timeframes",
                        "/api/proof/coverage",
                    )
                )
                for url in requests
            )
            assert not errors
        finally:
            context.close()
