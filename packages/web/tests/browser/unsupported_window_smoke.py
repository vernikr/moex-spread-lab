"""Unsupported FX windows retain identity and explain policy, not download failure."""

from _harness import expect, page_session, ready, serve_fixture, temporary_root

from proof_fixtures import screen_failures

MESSAGE = "unsupported-window tooltip smoke passed"


def scenario(browser):
    with (
        temporary_root() as root,
        serve_fixture(root, screen_failures) as url,
        page_session(browser, url + "/?universe=pair_screen") as page,
    ):
        ready(page)
        page.evaluate("""async () => {
          const {state} = await import('/static/js/state.js');
          const {buildPicker} = await import('/static/js/picker.js');
          const {renderWindowTable} = await import('/static/js/window-table.js');
          state.catalog.pair_screen.pairs.push({id:'CNYRUBF/TEST',near:'CNYRUBF',far:'TEST',family:'perpetual_quarterly_same_asset',
            from:null,to:null,observations:0,strategies:{mean_reversion:false,funding_only:false},
            proof_strategies:{mean_reversion:false,funding_only:false},
            data_diagnostics:{code:'historical_fx_swap_unsupported'},
            history_support:{requested_from:'2022-06-01',requested_till:'2022-09-15'}});
          buildPicker();
          const leaf = [...state.leaves.values()].find(l=>l.meta.id==='CNYRUBF/TEST');
          if (!leaf || leaf.enabled) throw Error('expected unsupported leaf');
          renderWindowTable({children:[leaf]},()=>{},()=>{});
        }""")
        row = page.locator("#window-list tbody tr")
        expect(row).to_contain_text("2022.06")
        expect(row).to_have_attribute(
            "title",
            "Расчёт до 05.12.2022 не поддерживается: нет подтверждённых данных фондирования",
        )
        expect(row.locator('[data-icon="download"]')).to_have_count(0)
        expect(row.locator("button")).to_be_disabled()
        expect(row.locator("input[type=checkbox]")).to_have_count(0)
        expect(row.locator(".window-ticker")).to_have_text("TEST")
        expect(row.locator("td").nth(3)).to_have_text("3")
