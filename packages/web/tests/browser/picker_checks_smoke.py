"""Integral checkboxes sweep only selectable leaves; honest mixed after exclusions."""

from _harness import PAIR_URL, expect, page_session, ready, serve_fixture, temporary_root

from proof_fixtures import fixture

BRANCH = "pair_screen|CNYRUBF"

INJECT_ENABLED_SIBLING = """async () => {
  // The offline fixture ships one selectable window per pair, so a second
  // selectable sibling is injected at the UI level to observe integral states
  // that need more than one; no server data is involved.
  const st = (await import('/static/js/state.js')).state;
  const picker = await import('/static/js/picker.js');
  const b = st.branches.get('pair_screen|CNYRUBF');
  const key = 'pair_screen||CNYRUBF/CRH7';
  const leaf = {
    key, branch: b, target: {universe: 'pair_screen', pair: 'CNYRUBF/CRH7'},
    meta: {}, period: '2026-01 — 2027-03', from: '2026-01-01', to: '2027-03-01', enabled: true,
  };
  st.leaves.set(key, leaf);
  b.children.push(leaf);
  picker.openBranch('pair_screen|CNYRUBF', '', '', false);
  picker.refreshChecks();
  return key;
}"""

CONFIRM_EXCLUSION = """async k => {
  // Mirror search-tuning's confirmed-exclusion path for an enabled window.
  const st = (await import('/static/js/state.js')).state;
  st.checked.delete(k);
  (await import('/static/js/strategy-form.js')).syncEditorScope();
  (await import('/static/js/picker.js')).refreshChecks();
}"""


def row(page, key):
    return page.locator(f'#window-list tr[data-leaf="{key}"]')


def integral(page, key):
    return page.locator(f'[data-branch="{key}"] .pick-check')


def run(page):
    ready(page)
    unavailable = page.evaluate(
        "k=>branches.get(k).children.filter(l=>!l.enabled).map(l=>l.key)", BRANCH
    )
    assert unavailable, "fixture must ship unavailable sibling windows"
    for key in unavailable:
        expect(row(page, key).locator("input")).to_have_count(0)
    branch_check = integral(page, BRANCH)
    expect(branch_check).not_to_be_checked()
    expect(branch_check).to_have_attribute("aria-checked", "false")

    # The branch integral sweeps only selectable leaves: windows without local
    # history render no checkbox anywhere, so they must not join state.checked
    # invisibly (that made the post-confirmation integral flip to mixed while
    # the visible selection stayed the same).
    branch_check.check()
    enabled_count = page.evaluate("k=>branches.get(k).children.filter(l=>l.enabled).length", BRANCH)
    assert page.evaluate("checked.size") == enabled_count
    assert not page.evaluate("keys=>keys.some(k=>checked.has(k))", unavailable)
    expect(branch_check).to_have_attribute("aria-checked", "true")

    injected = page.evaluate(INJECT_ENABLED_SIBLING)
    expect(integral(page, BRANCH)).to_have_attribute("aria-checked", "mixed")
    assert page.evaluate("checked.size") == enabled_count  # the injection checks nothing
    row(page, injected).locator("input").check()
    expect(integral(page, BRANCH)).to_have_attribute("aria-checked", "true")

    # A server exclusion of a selectable window leaves an honest mixed state.
    page.evaluate(CONFIRM_EXCLUSION, injected)
    assert not page.evaluate("k=>checked.has(k)", injected)
    expect(integral(page, BRANCH)).to_have_attribute("aria-checked", "mixed")

    # Native tri-state: from mixed, a click first selects every selectable leaf...
    branch_check.check()
    expect(branch_check).to_have_attribute("aria-checked", "true")
    assert page.evaluate("checked.size") == page.evaluate(
        "k=>branches.get(k).children.filter(l=>l.enabled).length", BRANCH
    )
    # ...and the next click clears the selection without resurrecting hidden keys.
    branch_check.uncheck()
    assert page.evaluate("checked.size") == 0
    expect(branch_check).to_have_attribute("aria-checked", "false")


def scenario(browser):
    with (
        temporary_root() as root,
        serve_fixture(root, fixture) as url,
        page_session(browser, url, PAIR_URL) as page,
    ):
        run(page)


if __name__ == "__main__":
    from _harness import standalone

    standalone(scenario)
