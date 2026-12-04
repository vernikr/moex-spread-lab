"""Each row displays its own last simulation, not an unrelated strategy draft."""

import json
import re

from _harness import (
    CAL_URL,
    expect,
    hold_response,
    page_session,
    post,
    ready,
    release_response,
    serve_fixture,
    temporary_root,
)

from proof_fixtures import two_calendar_windows

MESSAGE = "per-window simulation memory smoke passed"


def scenario(browser):
    with (
        temporary_root() as root,
        serve_fixture(root, two_calendar_windows) as url,
        page_session(browser, url, CAL_URL) as page,
    ):
        ready(page)
        assert (
            page.locator("#window-list table").evaluate("t=>getComputedStyle(t).tableLayout")
            == "auto"
        )
        assert page.evaluate("""async()=>{
          const {windowMonths}=await import('/static/js/window-table.js');
          return windowMonths('2025-06-17','2026-10-27')==='16'
            && windowMonths('2022-12-05','2022-12-15')==='0'
            && windowMonths('2024-01-31','2024-02-29')==='1';
        }""")
        page.evaluate("""async () => {
          const {state} = await import('/static/js/state.js');
          const {stopWindowReadings, paintWindowReadings} = await import('/static/js/window-table.js');
          const {rememberWindow, windowPlan} = await import('/static/js/window-memory.js');
          stopWindowReadings();
          const other = [...state.leaves.values()].find(l=>l.branch===state.branchId && l.enabled && l.key!==state.leafId);
          const plan = windowPlan(other);
          const reading = {status:'measured',run_id:'other-old',trades:77,closed_trades:76,open_positions:1,annualized_excess_pp:233.28,evaluation:structuredClone(state.payload.evaluation)};
          reading.evaluation.result.annualized_excess_pp=233.28;
          rememberWindow(plan.req,reading);
          window.memoryOther=other.key;
          window.memoryBefore=JSON.stringify(state.windowSnapshots.get(other.key));
          paintWindowReadings();
        }""")
        key = page.evaluate("memoryOther")
        other = page.locator(f'#window-list tr[data-leaf="{key}"]')
        expect(other.locator("[data-metric=rate]")).to_have_text("+233")
        with post(page):
            page.locator("#cstrategy").select_option("convergence_to_ruonia")
        ready(page)
        expect(other.locator("[data-metric=trades]")).to_have_text("77")
        expect(other).to_have_attribute("data-run-id", "other-old")
        assert page.evaluate(
            "async()=>JSON.stringify((await import('/static/js/state.js')).state.windowSnapshots.get(memoryOther))===memoryBefore"
        )
        # A completed group result deliberately replaces member snapshots, with cloned parameters.
        page.evaluate("""async () => {
          const {state}=await import('/static/js/state.js');
          const {rememberGroupWindows}=await import('/static/js/window-memory.js');
          const {paintWindowReadings}=await import('/static/js/window-table.js');
          const saved=state.windowSnapshots.get(memoryOther);
          const selection={...saved.req,strategy:'convergence_to_ruonia',parameters:{threshold_pp:1},initial_capital_rub:1000,slippage_ticks:99,timeframe:'1d'};
          const reading={...state.windowReadings.get(saved.cacheKey),run_id:'group-new',trades:12,annualized_excess_pp:0.012345};
          rememberGroupWindows({selected_parameters:selection.parameters,group:{members:[{target:state.leaves.get(memoryOther).target,selection,window_reading:reading}]}});
          selection.parameters.threshold_pp=999;
          if(state.windowSnapshots.get(memoryOther).req.parameters.threshold_pp!==1) throw Error('mutable request leak');
          paintWindowReadings();
        }""")
        expect(other.locator("[data-metric=rate]")).to_have_text("+0,0123")
        expect(other).to_have_attribute("data-run-id", "group-new")
        expect(other.locator("[data-metric=trades]")).to_have_attribute(
            "title", re.compile("общие параметры")
        )
        # A slow background response cannot overwrite a more recent foreground/group simulation.
        hold_response(page, "/windows")
        page.evaluate("""async () => {
          const {state}=await import('/static/js/state.js');
          state.windowReadings.delete(state.windowSnapshots.get(memoryOther).cacheKey);
          (await import('/static/js/window-table.js')).refreshWindowReadings(0);
        }""")
        page.wait_for_function("() => typeof window.releaseSmokeResponse==='function'")
        page.evaluate("""async () => {
          const {state}=await import('/static/js/state.js');
          const {rememberWindow}=await import('/static/js/window-memory.js');
          const saved=state.windowSnapshots.get(memoryOther);
          rememberWindow(saved.req,{status:'measured',run_id:'newer-than-background',trades:90,annualized_excess_pp:10,evaluation:structuredClone(state.payload.evaluation)},true);
        }""")
        release_response(page)
        ready(page)
        expect(other).to_have_attribute("data-run-id", "newer-than-background")
        assert page.evaluate("""async () => {
          const {state}=await import('/static/js/state.js');
          const {windowSnapshot,windowPlan}=await import('/static/js/window-memory.js');
          const leaf=state.leaves.get(memoryOther), epoch=state.datasetEpoch;
          state.datasetEpoch='different-generation';
          const epochSafe=windowSnapshot(leaf)===null;
          state.datasetEpoch=epoch;
          state.preferences.initial_capital_rub++;
          const settingsSafe=windowSnapshot(leaf)===null;
          const plan=windowPlan(leaf);
          const overridesSafe=!('initial_capital_rub' in plan.req) && !('slippage_ticks' in plan.req);
          const oldTimeframe=state.preferences.timeframe;
          state.preferences.timeframe='1h';
          const timeframeSafe=windowPlan(leaf).req.timeframe==='1h';
          state.preferences.timeframe=oldTimeframe;
          state.preferences.initial_capital_rub--;
          return epochSafe && settingsSafe && overridesSafe && timeframeSafe;
        }""")
        # Opening the row restores its last simulated strategy and parameters.
        with post(page):
            other.locator("button").click()
        ready(page)
        expect(page.locator("#cstrategy")).to_have_value("convergence_to_ruonia")
        expect(page.locator("#focus-editor input[data-axis=threshold_pp]")).to_have_value("1")

        # A real no-winner response carries explicit rejection counts into the UI.
        result = page.evaluate("""async()=>({...((await import('/static/js/state.js')).state.preferences),
          status:'no_admissible_candidate',selected_parameters:null,
          reason:'Среди испытанных вариантов допустимого результата не найдено.',
          rejection_summary:[{reason:'CNYRUBF/CRH5: Свободные средства недостаточны для маржи.',trials:158}],
          strategy_search:{target_count:1}})""")
        page.route(
            "**/api/proof/optimize",
            lambda route: route.fulfill(
                status=200, content_type="application/json", body=json.dumps(result)
            ),
        )
        with post(page, "optimize"):
            page.locator("#auto-tune").click()
        ready(page)
        expect(page.locator("#tune-state")).to_contain_text(
            "Свободные средства недостаточны для маржи."
        )
        expect(page.locator("#tune-state")).to_contain_text("158 испытаний")

        # A catalog rebuild prunes memory of vanished windows and of strategies the
        # active timeframe cannot run (#482).
        pruned = page.evaluate("""async () => {
          const {state}=await import('/static/js/state.js');
          const {buildPicker}=await import('/static/js/picker.js');
          const live=[...state.leaves.values()].find(l=>l.enabled);
          const gone='pair_screen||GONE/GONE';
          const req={universe:'pair_screen',pair:'GONE/GONE',strategy:'mean_reversion',parameters:{}};
          state.checked.add(gone);
          state.windowSnapshots.set(gone,{req,common:false,cacheKey:'x'});
          state.windowPlans.set(gone,{req,common:false});
          state.formStates.set(gone+'|mean_reversion',req);
          state.windowReadings.set(JSON.stringify([gone,'mean_reversion']),{status:'measured'});
          state.windowReadings.set('not-json',{status:'measured'});
          const carry={...live.target,strategy:'funding_only',parameters:{}};
          state.windowPlans.set(live.key,{req:carry,common:false});
          const oldTimeframe=state.preferences.timeframe;
          state.preferences.timeframe='1h';
          buildPicker();
          state.preferences.timeframe=oldTimeframe;
          return {
            checked: state.checked.has(gone),
            snapshot: state.windowSnapshots.has(gone),
            plan: state.windowPlans.has(gone),
            form: state.formStates.has(gone+'|mean_reversion'),
            readings: [...state.windowReadings.keys()].some(k=>k.includes('GONE')||k==='not-json'),
            carryOn1h: state.windowPlans.has(live.key),
            liveLeafKept: state.leaves.has(live.key),
          };
        }""")
        assert pruned == {
            "checked": False,
            "snapshot": False,
            "plan": False,
            "form": False,
            "readings": False,
            "carryOn1h": False,
            "liveLeafKept": True,
        }, pruned
        # A cancelled settings edit cannot leak the margin method into a later save.
        page.locator("#open-settings").click()
        page.evaluate("""() => {
          const s=document.getElementById('global-margin-method');
          s.append(Object.assign(document.createElement('option'),{value:'leaked',textContent:'x'}));
          s.value='leaked';
        }""")
        page.locator("#cancel-settings").click()
        page.locator("#open-settings").click()
        expect(page.locator("#global-margin-method")).to_have_value("constant_10pct_larger_leg")
        page.locator("#cancel-settings").click()
