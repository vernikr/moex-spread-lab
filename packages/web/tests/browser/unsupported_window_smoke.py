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
        # The unsupported note is appended, so the period/coverage details survive (#483).
        expect(row).to_have_attribute(
            "title",
            "2022-06-01 — 2022-09-15 · Расчёт до 05.12.2022 не поддерживается: "
            "нет подтверждённых данных фондирования",
        )
        expect(row.locator('[data-icon="download"]')).to_have_count(0)
        expect(row.locator("button")).to_be_enabled()
        expect(row.locator("input[type=checkbox]")).to_have_count(0)
        expect(row.locator(".window-ticker")).to_have_text("TEST")
        expect(row.locator("td").nth(3)).to_have_text("3")
        # The full source-price view is available for eligible windows as well.
        page.reload()
        ready(page)
        page.locator("#inspect-prices").click()
        expect(page.locator("#chart-scope")).to_contain_text("Просмотр цен")
        expect(page.locator("#charts canvas").first).to_be_visible()
        expect(page.locator("#inspect-prices")).to_contain_text("Вернуться")
        page.locator("#inspect-prices").click()
        ready(page)
        # Missing tariff/input terms must block finance without erasing raw charts.
        page.route(
            "**/api/proof/run",
            lambda route: route.fulfill(
                status=200,
                content_type="application/x-ndjson",
                body='{"type":"error","error":"no tariff group assigned for GDZ6"}\n',
            ),
        )
        page.reload()
        expect(page.locator("#chart-scope")).to_contain_text("Просмотр цен")
        expect(page.locator("#charts canvas").first).to_be_visible()
        expect(page.locator("#status")).to_contain_text("no tariff group")
        assert page.evaluate("payload===null")
        # The inspection notice replaces the "loading prices" placeholder (#481).
        ledger = page.locator("#ledger-table")
        expect(ledger).to_contain_text("Просмотр локальных цен")
        expect(ledger).not_to_contain_text("Загружаются доступные цены")
        expect(page.locator("#ledger-table #notes")).to_have_count(1)
        page.unroute("**/api/proof/run")
        # A real registered pair retains source-price inspection when optimization
        # eligibility is absent. The backend still reads only its local inputs.
        page.reload()
        ready(page)
        page.evaluate("""async () => {
          const {state}=await import('/static/js/state.js');
          const {buildPicker,openBranch}=await import('/static/js/picker.js');
          const pair=state.catalog.pair_screen.pairs.find(p=>p.id==='CNYRUBF/CRZ6');
          pair.strategies={mean_reversion:false,funding_only:false};
          pair.proof_strategies={mean_reversion:false,funding_only:false};
          pair.status='unsupported_history';
          pair.data_diagnostics={code:'historical_fx_swap_unsupported'};
          buildPicker();
          openBranch('pair_screen|CNYRUBF',pair.id);
        }""")
        expect(page.locator("#chart-scope")).to_contain_text("Просмотр цен")
        expect(page.locator("#charts canvas").first).to_be_visible()
        expect(page.locator("#period-result")).to_be_hidden()
        expect(page.locator("#auto-tune")).to_be_disabled()
        assert page.evaluate("payload===null")
        expect(
            page.locator('#window-list tr[data-leaf="pair_screen||CNYRUBF/CRZ6"] input')
        ).to_have_count(0)
        # Pair leg prices carry a ruble sign only for ruble-quoted perpetuals (#481).
        signs = page.evaluate("""async () => {
          const {state, legPrice} = await import('/static/js/state.js');
          const saved = [state.universe, state.leafId];
          const out = {};
          for (const near of ['CNYRUBF', 'GLDRUBF', 'SBERF', 'IMOEXF', 'RGBIF', 'BTCUSDF']) {
            const key = 'probe|' + near;
            state.leaves.set(key, {key, meta: {near}});
            [state.universe, state.leafId] = ['pair_screen', key];
            out[near] = legPrice(1).endsWith('₽');
            state.leaves.delete(key);
          }
          [state.universe, state.leafId] = saved;
          return out;
        }""")
        assert signs == {
            "CNYRUBF": True,
            "GLDRUBF": True,
            "SBERF": True,
            "IMOEXF": False,
            "RGBIF": False,
            "BTCUSDF": False,
        }, signs
