"""Pointer resizing and saved layout restore stay bound to one shared drag helper."""

from _harness import CAL_URL, idle, page_session, ready, serve_fixture, temporary_root

from proof_fixtures import two_calendar_windows

MESSAGE = "layout resizer smoke passed"


def _drag(page, selector: str, dx: int = 0, dy: int = 0) -> None:
    handle = page.locator(selector)
    box = handle.bounding_box()
    assert box is not None, selector
    x = box["x"] + box["width"] / 2
    y = box["y"] + box["height"] / 2
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x + dx, y + dy, steps=3)
    page.mouse.up()


def scenario(browser):
    with (
        temporary_root() as root,
        serve_fixture(root, two_calendar_windows) as url,
        page_session(browser, url, CAL_URL) as page,
    ):
        key = page.evaluate("import('/static/js/constants.js').then(m => m.LAYOUT_STORAGE_KEY)")
        column = page.locator("#resize-selection")
        initial_width = int(column.get_attribute("aria-valuenow"))
        _drag(page, "#resize-selection", dx=24)
        page.wait_for_function(
            "({key, initial}) => Number(JSON.parse(localStorage.getItem(key)).selection) > initial",
            arg={"key": key, "initial": initial_width},
        )
        saved_width = int(column.get_attribute("aria-valuenow"))
        assert saved_width > initial_width
        assert not page.locator("body").evaluate("node => node.classList.contains('is-resizing')")

        split = page.locator("#resize-selection-lists")
        initial_split = int(split.get_attribute("aria-valuenow"))
        _drag(page, "#resize-selection-lists", dy=36)
        page.wait_for_function(
            "({key, initial}) => Number(JSON.parse(localStorage.getItem(key)).selectionSplit) > initial",
            arg={"key": key, "initial": initial_split},
        )
        saved_split = int(split.get_attribute("aria-valuenow"))
        assert saved_split > initial_split
        assert not page.locator("body").evaluate(
            "node => node.classList.contains('is-resizing-row')"
        )

        page.reload()
        ready(page)
        idle(page)
        assert int(page.locator("#resize-selection").get_attribute("aria-valuenow")) == saved_width
        assert (
            int(page.locator("#resize-selection-lists").get_attribute("aria-valuenow"))
            == saved_split
        )
