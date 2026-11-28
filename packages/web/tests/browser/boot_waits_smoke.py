"""Delayed catalog has honest progress; optional coverage never blocks the picker."""

from _harness import expect, serve_fixture, temporary_root

from proof_fixtures import screen_failures

MESSAGE = "boot waits smoke passed"


def scenario(browser):
    with temporary_root() as root, serve_fixture(root, screen_failures) as base:
        context = browser.new_context()
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        catalog = []
        coverage = []
        page.route("**/api/proof/catalog", lambda route: catalog.append(route))
        page.route("**/api/proof/coverage", lambda route: coverage.append(route))
        try:
            page.goto(base, wait_until="domcontentloaded")
            page.wait_for_function("""() => ['settings', 'strategies', 'timeframes'].every(
              name => performance.getEntriesByName('boot:/api/' + name).length > 0)""")
            expect(page.locator("#progress-pill")).to_contain_text("Ожидание: каталог")
            assert "%" not in page.locator("#progress-pill").inner_text()
            assert page.locator("#render-progress").get_attribute("aria-valuenow") is None
            assert catalog
            route = catalog.pop()
            route.fulfill(response=route.fetch())
            expect(page.locator("#open-settings")).to_be_enabled()
            page.wait_for_function("() => Boolean(window.leaves?.size)")
            assert coverage
            assert (
                page.evaluate("performance.getEntriesByName('boot:/api/proof/catalog').length") == 1
            )
            route = coverage.pop()
            route.fulfill(response=route.fetch())
            assert not errors
        finally:
            context.close()


if __name__ == "__main__":
    from _harness import standalone

    standalone(scenario)
