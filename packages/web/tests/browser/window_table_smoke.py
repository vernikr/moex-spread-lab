"""Window metrics, chart bands, journal/CSV evidence and unavailable-return diagnostics."""

import csv
import json
import re
from pathlib import Path

from _harness import (
    CAL_URL,
    PAIR_URL,
    apply_settings,
    edit_parameters,
    expect,
    expect_api_json,
    hold_response,
    lamp_matches_field,
    page_session,
    post,
    ready,
    release_response,
    serve_fixture,
    table_matches_chart,
    temporary_root,
    ui_only_trials,
)

from moex_spread_lab.proof.proof_search import research_run
from moex_spread_lab.proof.service import ProofService
from proof_fixtures import PAIR, two_calendar_windows
from proof_fixtures import fixture as pair_fixture


def row(page, key):
    return page.locator(f'#window-list tr[data-leaf="{key}"]')


def open_row(page, target):
    with post(page):
        target.locator("button").click()
    ready(page)
    table_matches_chart(page)


def download(page):
    if not page.locator("#download-csv").is_visible():
        page.locator("#toggle-summary").click()
    with page.expect_download() as data:
        page.locator("#download-csv").click()
    text = Path(data.value.path()).read_text()
    return text, list(
        csv.DictReader(line for line in text.splitlines() if not line.startswith("#"))
    )


def presentation(page):
    labels = page.locator(".pane-toolbar button").all_text_contents()
    assert all(label.startswith(f"{i} · ") for i, label in enumerate(labels, 1))
    expect(page.locator('[data-pane="h-drawdown"]')).to_have_attribute("aria-expanded", "false")
    assert page.locator("#strategy-form").evaluate("n=>getComputedStyle(n).borderTopWidth") == "1px"
    assert (
        page.locator("#strategy-form").evaluate("n=>getComputedStyle(n).borderTopStyle") == "solid"
    )
    rows = page.locator("#window-list tr[data-leaf]").evaluate_all(
        "ns=>ns.filter(n=>n.dataset.to).map(n=>({from:n.dataset.from,to:n.dataset.to,text:n.querySelector('button').textContent,wrap:getComputedStyle(n.querySelector('button')).whiteSpace}))"
    )
    dates = [(r["to"], r["from"]) for r in rows]
    assert dates == sorted(dates, reverse=True)
    assert all(re.fullmatch(r"\d{2}\.\d{4}", r["text"]) and r["wrap"] == "nowrap" for r in rows)


def metric_columns_fit(page):
    """Auto-sized columns must fit their actual content rather than old fixed widths."""
    measurements = page.evaluate("""() => {
      const results = [];
      for (const width of [260, 320, 420]) {
        const host = document.createElement('div');
        host.style.cssText = `position:fixed;left:-10000px;top:0;width:${width}px`;
        const table = document.querySelector('#window-list table').cloneNode(true);
        host.append(table); document.body.append(host);
        try {
          const row = table.querySelector('tbody tr[data-leaf]');
          row.querySelector('[data-metric=trades]').textContent = '123456';
          row.querySelector('[data-metric=rate]').textContent = '−123456,78';
          const cells = [...table.querySelectorAll('th')].slice(2);
          cells.push(row.querySelector('[data-metric=trades]'), row.querySelector('[data-metric=rate]'), row.querySelector('.pick-name'));
          for (const cell of cells) {
            const range = document.createRange(); range.selectNodeContents(cell);
            const style = getComputedStyle(cell);
            results.push({width, text:cell.textContent,
              textWidth:range.getBoundingClientRect().width,
              available:cell.clientWidth-parseFloat(style.paddingLeft)-parseFloat(style.paddingRight)});
          }
        } finally { host.remove(); }
      }
      return results;
    }""")
    assert all(m["textWidth"] <= m["available"] + 1 for m in measurements), measurements


def bands(page):
    page.locator("#chart-h-spread-raw").wait_for()
    return page.evaluate(
        "Object.fromEntries(Object.entries(document.getElementById('chart-h-spread-raw')._signalLevels).map(([k,s])=>[k,s.data()]))"
    )


def window_list_checks(page, a, b):
    """Rate colour follows the sign; the selected date is plain with a live tooltip."""
    positive = row(page, a).locator("[data-metric=rate]")
    expect(positive).to_have_class(re.compile(r"\bpos\b"))
    expect(positive).to_have_class(re.compile(r"\bref\b"))
    assert "warn" not in (positive.get_attribute("class") or "")
    assert positive.evaluate("n=>getComputedStyle(n).color") == "rgb(120, 224, 180)"
    assert positive.evaluate("n=>getComputedStyle(n).fontStyle") == "normal"
    selected = row(page, a).locator("button.pick-name")
    assert selected.evaluate("n=>getComputedStyle(n).fontWeight") == "400"
    assert selected.evaluate("n=>getComputedStyle(n).color") == "rgb(194, 209, 223)"
    assert selected.get_attribute("title")
    # The selected date receives the pointer (its tooltip shows), not the row behind it.
    hit = selected.evaluate(
        "n=>{const r=n.getBoundingClientRect();const e=document.elementFromPoint(r.x+r.width/2,r.y+r.height/2);return e===n||n.contains(e)}"
    )
    assert hit, "selected date does not receive the pointer, so its tooltip never shows"
    assert row(page, b).locator("[data-metric=rate]").get_attribute("class").count("warn") == 0


# Injects a liquid [L, R] into the shown reading (the liquid fixture is too short for a
# measured liquid run); the setting key changes with the mode, so the snapshot is rebuilt.
LIQUID_MONTHS_INJECT = """async ({mode, leaf}) => {
  const {state} = await import('/static/js/state.js');
  const {paintWindowReadings} = await import('/static/js/window-table.js');
  const {windowPlan} = await import('/static/js/window-memory.js');
  const {proofPlanKey} = await import('/static/js/strategy-plans.js');
  const old = state.windowSnapshots.get(leaf);
  const reading = {...structuredClone(state.windowReadings.get(old.cacheKey).reading)};
  state.preferences.liquidity_period = mode;
  const plan = windowPlan(state.leaves.get(leaf));
  const key = proofPlanKey(plan.req);
  if (mode === 'full') delete reading.liquid_window;
  else reading.liquid_window = {first_session: '2025-07-01', last_session: '2025-08-14'};
  state.windowReadings.set(key, {target: leaf, reading});
  state.windowSnapshots.set(leaf, {req: plan.req, common: plan.common, cacheKey: key});
  paintWindowReadings();
}"""


def months_text(page, leaf="pair_screen||CNYRUBF/CRZ6"):
    return row(page, leaf).locator("[data-metric=months]").text_content()


PAIR_LEAF = "pair_screen||CNYRUBF/CRZ6"


def run_liquid_months(page, url, root):
    """Months column: "liquid of total" under a liquid sub-period, the total alone otherwise."""
    ready(page)
    edit_parameters(page, entry=0.8, exit=0.1, lookback=6)
    row(page, "pair_screen||CNYRUBF/CRZ6").locator("input").check()
    expect(row(page, "pair_screen||CNYRUBF/CRZ6").locator("[data-metric=trades]")).not_to_have_text(
        "—"
    )
    full = months_text(page)
    assert full.isdigit(), full
    page.evaluate(LIQUID_MONTHS_INJECT, {"mode": "kadane_log", "leaf": PAIR_LEAF})
    assert re.fullmatch(rf"\d+ из {full}", months_text(page)), months_text(page)
    page.evaluate(LIQUID_MONTHS_INJECT, {"mode": "full", "leaf": PAIR_LEAF})
    assert months_text(page) == full, months_text(page)


def calendar_liquid_months(page, leaf):
    """Calendar windows show \"liquid of total\" months too (#669): own native spread volume."""
    full = months_text(page, leaf)
    assert full.isdigit(), full
    page.evaluate(LIQUID_MONTHS_INJECT, {"mode": "kadane_discrete", "leaf": leaf})
    assert re.fullmatch(rf"\d+ из {full}", months_text(page, leaf)), months_text(page, leaf)
    page.evaluate(LIQUID_MONTHS_INJECT, {"mode": "full", "leaf": leaf})
    assert months_text(page, leaf) == full, months_text(page, leaf)


def calendar_steps(page):
    a, b = "calendar_native|SR|SRH3/SRM3", "calendar_native|SR|SRM3/SRU3"
    table_matches_chart(page)
    presentation(page)
    metric_columns_fit(page)
    window_list_checks(page, a, b)
    calendar_liquid_months(page, a)
    assert page.locator("#window-list th").all_text_contents() == [
        "",
        "Тикер",
        "Начало",
        "Мес.",
        "Сд.",
        "п.п./г",
    ]
    expect(page.locator("#window-list [data-gate]")).to_have_count(0)
    expect(row(page, b).locator("[data-metric=trades]")).to_have_text("0")
    expect(row(page, b).locator("[data-metric=rate]")).to_have_text("0")
    raw = page.locator("#chart-h-spread-raw")
    expect(raw).to_be_visible()
    expect(raw).to_have_attribute("data-signal-lines", "2")
    assert page.evaluate(
        "Object.values(document.getElementById('chart-h-spread-raw')._signalLevels).every(s=>s.options().lineWidth===1)"
    )
    before = bands(page)
    for mode in ("raw", "garch"):
        page.locator("#norm").select_option(mode)
        assert bands(page) == before
    edit_parameters(page, clookback=10)
    assert bands(page) != before
    open_row(page, row(page, b))
    open_row(page, row(page, a))
    expect(page.locator("#clookback")).to_have_value("10")


def ledger_steps(page):
    page.locator("#tab-table").click()
    entry = page.locator("#ledger-table .badge.entry").first
    expect(entry).to_contain_text("контр.")
    entry.click()
    page.locator("tr.fill.entry").first.click()
    expect(page.locator("tr.card")).to_contain_text("контрактов:")
    text, rows = download(page)
    assert {"contracts_held", "entry_contracts", "exit_contracts"} <= rows[0].keys()
    for metadata in (
        "# scope: full_history",
        '"validation_percent":25',
        '"initial_capital_rub":60000',
        '"fill":"reference_same_bar"',
    ):
        assert metadata in text
    assert any(r["period"] == "validation" for r in rows)
    expect(page.locator("#ev-selection")).to_contain_text("размер: по свободному капиталу")
    assert {r["date"]: int(r["entry_contracts"]) for r in rows if int(r["entry_contracts"])} == {
        t["entry"]["date"]: t["quantity"] for t in page.evaluate("payload.trades")
    }
    assert {r["date"]: int(r["contracts_held"]) for r in rows} == {
        r["date"]: r["quantity"] for r in page.evaluate("payload.ledger")
    }
    page.evaluate("""async () => {
      const {state} = await import('/static/js/state.js');
      const {renderSummary, renderEvidence} = await import('/static/js/ledger.js');
      state.payload.summary.displayed_trade_net_rounding_delta_rub = -0.01;
      renderSummary(); renderEvidence();
    }""")
    tile = page.locator("#tiles .tile").filter(has_text="Округление сделок")
    expect(tile).to_have_count(1)
    expect(tile.locator("small")).to_contain_text("сумма показанных сделок")


def run_windows(page, url, root):
    calendar_steps(page)
    page.goto(url + PAIR_URL)
    ready(page)
    edit_parameters(page, entry=0.8, exit=0.1, lookback=6)
    assert page.evaluate(
        "payload.execution_reference && payload.trades.every(t=>t.signal.date===t.entry.date)"
    )
    cny, cal = "pair_screen||CNYRUBF/CRZ6", "calendar_native|SR|SRH3/SRM3"
    row(page, cny).locator("input").check()
    open_row(page, page.locator('[data-branch="calendar_native|SR"]'))
    with expect_api_json(page, "/api/proof/plateau") as profile:
        row(page, cal).locator("input").check()
    assert profile["data"]["status"] == "measured" and profile["data"]["execution_reference"]
    expect(page.locator("#compatibility")).not_to_be_visible()
    expect(row(page, cal)).to_have_attribute("data-reference", "true")
    open_row(page, row(page, cal))
    hold_response(page, "/windows")
    page.evaluate("windowReadings.clear();refreshWindowReadings(0)")
    page.wait_for_function("() => typeof window.releaseSmokeResponse==='function'")
    open_row(page, page.locator('[data-branch="pair_screen|CNYRUBF"]'))
    release_response(page)
    table_matches_chart(page)
    expect(page.locator('#window-list tr[data-leaf^="calendar_native"]')).to_have_count(0)
    apply_settings(page, global_capital=60000, global_slippage=2.5, validation_percent=25)
    table_matches_chart(page)
    assert page.evaluate("payload.summary.max_quantity") > 1
    ledger_steps(page)
    assert "проверка:" in row(page, cny).locator("[data-metric=rate]").get_attribute("title")
    assert page.evaluate(
        "performance.getEntriesByType('resource').every(r=>!r.name.endsWith('/optimize'))"
    )
    page.locator('[data-branch="pair_screen|BTCUSDF"] button').click()
    missing = row(page, "pair_screen||BTCUSDF/BTZ6")
    expect(missing.locator("[data-icon=download]")).to_be_visible()
    for metric in ("trades", "rate"):
        expect(missing.locator("[data-metric=" + metric + "]")).to_have_text("—")


def funding_fixture(root):
    from funding_fixtures import change, fixture, weekend

    days = fixture(root)
    # HTTP catalogs require a published RUONIA snapshot, even for this pair-only fixture.
    ruonia = root / "data/benchmark-cache/CBR_RUONIA.json"
    ruonia.parent.mkdir(parents=True, exist_ok=True)
    ruonia.write_text(json.dumps({"rows": [{"date": str(days[0]), "rate": 15.0}]}))
    weekend(root)
    change(
        root,
        "CNYRUBF",
        {days[16]: 0, days[17]: -0.04, days[18]: None, days[19]: None, days[20]: 0.04},
    )


def run_funding(page, url, root):
    from funding_fixtures import WEEKEND_PAIR, change

    days = [
        r["begin"][:10]
        for r in json.loads((root / "data/w1/candles/CNYRUBF_1d.json").read_text())["rows"]
    ]
    page.locator("#tab-table").click()
    estimated = page.locator("tr[data-period]").filter(has_text=days[18])
    for text in ("Расчётная ставка", days[17], days[20]):
        expect(estimated).to_contain_text(text)
    _, rows = download(page)
    exported = {r["date"]: r for r in rows}
    assert set(days[16:21]) <= exported.keys()
    assert exported[days[18]]["funding_rate_kind"] == "midpoint"
    assert exported[days[18]]["funding_left_date"] == days[17]
    assert exported[days[18]]["funding_right_date"] == days[20]
    expect(page.locator("tr[data-period]").filter(has_text=days[16])).to_contain_text(
        "Опубликованная ставка: 0"
    )
    page.goto(url + PAIR_URL.replace("CNYRUBF%2FCRZ6", WEEKEND_PAIR.replace("/", "%2F")))
    ready(page)
    page.locator("#tab-table").click()
    _, rows = download(page)
    assert {"2025-08-16", "2025-08-17"} <= {r["date"] for r in rows}
    for day in ("2025-08-16", "2025-08-17"):
        expect(page.locator("tr[data-period]").filter(has_text=day)).to_contain_text(
            "не было отдельного клиринга"
        )
    change(root, "CNYRUBF", dict.fromkeys(days[17:21]))
    # Refresh publication now promotes history into the immutable generation. Mutate
    # the fixture's effective source, not only its superseded legacy copy.
    from funding_fixtures import page as history_page

    legacy = history_page(root, "CNYRUBF")
    generated = root / "data/w1/history" / legacy.parent.name / legacy.name
    if generated.exists():
        generated.write_bytes(legacy.read_bytes())
    from mart_http_fixtures import publish_fixture_mart

    publish_fixture_mart(root)
    page.reload()
    ready(page)
    _check_unbridgeable_rate_gap(page)


def _check_unbridgeable_rate_gap(page):
    """#505: a SWAPRATE gap the midpoint rule cannot bridge disables the window up front.

    The catalog marks every strategy unavailable with the gap as the reason, so the
    picker never offers the window; the server-side exclusion of the same gap stays
    as defence in depth for API callers (covered by `test_proof_funding.py`).
    """
    cny = page.locator('[data-branch="pair_screen|CNYRUBF"] .pick-check')
    expect(cny).to_be_disabled()
    expect(cny).not_to_be_checked()
    page.locator('[data-branch="pair_screen|CNYRUBF"] .pick-name').click()
    gap = row(page, "pair_screen||CNYRUBF/CRZ6")
    expect(gap).to_have_class(re.compile(r"\bunavailable\b"))
    expect(gap.locator(".pick-check")).to_have_count(0)
    expect(gap.locator(".window-download")).to_have_attribute("title", re.compile("без ставки: 4"))
    gazp = page.locator('[data-branch="pair_screen|GAZPF"] .pick-check')
    gazp.check()
    expect(gazp).to_be_checked()
    expect(cny).not_to_be_checked()


def shortfall_fixture(root):
    two_calendar_windows(root)
    trade = research_run(ProofService(root), PAIR, optimize=False, include_plateau=False)["trades"][
        0
    ]
    path = root / "data/w1/candles/CNYRUBF_1d.json"
    data = json.loads(path.read_text())
    delta = -1 if trade["side"] == "long_spread" else 1
    for candle in data["rows"]:
        if candle["begin"][:10] > trade["entry"]["date"]:
            for field in ("open", "close", "high", "low"):
                candle[field] += delta
    path.write_text(json.dumps(data))


def run_shortfall(page, url, root):
    expected = research_run(ProofService(root), PAIR, optimize=False, include_plateau=False)
    edit_parameters(page, entry=0.8, exit=0.1, lookback=6)
    current = row(page, "pair_screen||CNYRUBF/CRZ6")
    expect(current).to_have_attribute("data-reading", "measured")
    expect(current).to_have_attribute("data-rate-state", "measured")
    expect(current).to_have_attribute("data-run-id", expected["run_id"])
    expect(current.locator("[data-metric=trades]")).to_have_text(str(expected["summary"]["trades"]))
    result_rate = expected["evaluation"]["result"]["annualized_excess_pp"]
    assert result_rate is not None, "annual-excess.v2 keeps a finite TWR rate on shortfall windows"
    checks = expected["evaluation"]["account_checks"]
    assert checks["cash_shortfall_rows"] > 0
    rate = current.locator("[data-metric=rate]")
    expect(rate).to_have_text(
        page.evaluate(
            "x => new Intl.NumberFormat('ru-RU', {maximumSignificantDigits: 3, useGrouping: false, signDisplay: 'exceptZero'}).format(x)",
            result_rate,
        )
    )
    title = rate.get_attribute("title")
    for text in (
        "Дефицит свободных средств",
        checks["first_cash_shortfall_date"],
        page.evaluate("x=>fmt(x,2)", checks["minimum_free_cash_rub"]),
        "минимум",
        "годовая оценка — TWR по дефицитному пути, не прямое отношение концов",
    ):
        assert text in title
    for retired in ("Годовая оценка недоступна", "Входы могли пройти раньше"):
        assert retired not in title
    expect(rate).to_have_attribute("tabindex", "0")
    expect(rate).to_have_attribute("aria-label", title)
    assert_free_pane_and_underwater_tooltip(page, checks)
    apply_settings(page, validation_percent=25)
    page.locator("#lookback + .plateau-dot").hover()
    tip = page.locator("#plateau-tip")
    expect(tip).not_to_contain_text("Проверка:")
    expect(tip).not_to_contain_text("Соседи на обучении")
    lamp_matches_field(page, page.evaluate("payload.plateau.fields.lookback"))


def pane_paths(pane):
    return pane.evaluate("""async row => {
      const {state} = await import('/static/js/state.js');
      const target = state.charts[0].panes().find(p => p.getHTMLElement() === row);
      return target.getSeries().map(s => s.data());
    }""")


def assert_drawdown_pane(page):
    cum = page.locator("#chart-h-cum")
    drawdown = page.locator("#chart-h-drawdown")
    cum_toggle = page.locator('button[aria-controls="chart-h-cum"]')
    toggle = page.locator('button[aria-controls="chart-h-drawdown"]')
    expect(cum).to_be_visible()
    expect(cum).not_to_contain_text("просадка")
    expect(toggle).to_have_attribute("aria-expanded", "false")
    expect(drawdown).to_be_hidden()
    toggle.click()
    expect(toggle).to_have_attribute("aria-expanded", "true")
    expect(drawdown.locator(".pane-overlay")).to_contain_text("ПРОСАДКА ОТ ТЕКУЩЕГО ПИКА")
    (net_path,) = pane_paths(cum)
    (loss_path,) = pane_paths(drawdown)
    ledger = page.evaluate("payload.ledger.map(r => [r.date, r.cumulative_net_rub])")
    peak = float("-inf")
    for (date, net), pnl, loss in zip(ledger, net_path, loss_path, strict=True):
        peak = max(peak, net)
        assert pnl == {"time": date, "value": net}
        assert loss == {"time": date, "value": net - peak}
    cum_toggle.click()
    expect(cum).to_be_hidden()
    expect(drawdown).to_be_visible()
    drawdown.locator("td").nth(1).hover()
    expect(page.locator("#tip")).to_contain_text("просадка")
    cum_toggle.click()
    toggle.click()
    expect(drawdown).to_be_hidden()
    expect(cum.locator(".pane-overlay")).to_contain_text("КУМУЛЯТИВНЫЙ НЕТТО")


def assert_multipane_controls(page) -> None:
    """Shared timeline, independent pane visibility, no secondary price scale."""
    toolbar = page.locator('#charts > .pane-toolbar[role="toolbar"]')
    expect(toolbar).to_be_visible()
    assert page.evaluate("window.LightweightCharts.version()") == "5.4.0"
    assert page.evaluate("""async () => {
      const {charts} = (await import('/static/js/state.js')).state;
      return charts.length === 1 && charts[0].panes()[0].priceScale('left').width() === 0;
    }""")
    assert_drawdown_pane(page)
    # Collapsing all other panes leaves the last visible pane's button disabled (LWC v5.4.0 constraint).
    for key in ("h-spread-raw", "h-vol", "h-fund", "h-cum"):
        btn = page.locator(f'button[aria-controls="chart-{key}"]')
        if btn.count() and btn.get_attribute("aria-expanded") == "true":
            btn.click()
    spread_btn = page.locator('button[aria-controls="chart-h-spread"]')
    expect(spread_btn).to_be_disabled()
    expect(spread_btn).to_have_attribute("aria-expanded", "true")
    for key in ("h-spread-raw", "h-vol", "h-fund", "h-cum"):
        btn = page.locator(f'button[aria-controls="chart-{key}"]')
        if btn.count() and btn.get_attribute("aria-expanded") == "false":
            btn.click()
    expect(spread_btn).to_be_enabled()


def assert_free_pane_and_underwater_tooltip(page, checks) -> None:
    """The Free Capital pane starts collapsed, renders both baseline regions and
    describes the hovered bar's underwater episode."""
    assert_multipane_controls(page)
    pane = page.locator("#chart-h-free")
    toggle = page.locator('button[aria-controls="chart-h-free"]')
    expect(toggle).to_have_attribute("aria-expanded", "false")
    expect(pane).to_be_hidden()
    toggle.click()
    expect(pane).to_be_visible()
    expect(pane.locator("canvas").first).to_be_visible()
    episode = page.evaluate(
        """() => {
          const l = payload.ledger;
          let bi = -1;
          l.forEach((r, i) => {
            if (r.free_cash_rub != null && (bi < 0 || r.free_cash_rub < l[bi].free_cash_rub)) bi = i;
          });
          let s = bi;
          while (s > 0 && l[s - 1].free_cash_rub != null && l[s - 1].free_cash_rub < 0) s--;
          let e = bi;
          let minFree = l[s].free_cash_rub;
          while (e + 1 < l.length && l[e + 1].free_cash_rub != null && l[e + 1].free_cash_rub < 0) {
            e++;
            minFree = Math.min(minFree, l[e].free_cash_rub);
          }
          return { bar: bi, start: l[s].date, bars: e - s + 1, min: minFree, ongoing: e === l.length - 1 };
        }"""
    )
    dates = page.evaluate("payload.ledger.map(r => r.date)")
    date_index = {d: i for i, d in enumerate(dates)}
    episodes_seen = page.evaluate(
        """() => {
          let n = 0;
          let inRun = false;
          for (const r of payload.ledger) {
            const neg = r.free_cash_rub != null && r.free_cash_rub < 0;
            if (neg && !inRun) { n++; inRun = true; } else if (!neg) inRun = false;
          }
          return n;
        }"""
    )
    assert episodes_seen == checks["underwater_episodes"]
    box = page.locator("#chart-h-free").locator("td").nth(1).locator("canvas").first.bounding_box()
    plot = box["width"]
    count = len(dates)
    tip = page.locator("#tip")

    def hover_bar(target):
        """Hover one bar of the free pane, self-correcting from the tooltip date."""
        index = target
        for _ in range(6):
            page.mouse.move(
                box["x"] + plot * (index + 0.5) / (count + 3), box["y"] + box["height"] / 2
            )
            expect(tip).to_be_visible()
            observed = page.evaluate(
                "() => (document.querySelector('#tip')?.textContent || '').slice(0, 10)"
            )
            seen = date_index.get(observed)
            if seen is None or seen == target:
                return
            index += target - seen
        raise AssertionError(f"crosshair never reached {dates[target]} on the free pane")

    hover_bar(episode["bar"])
    expect(tip).to_contain_text("свободный капитал")
    expect(tip).to_contain_text("дефицит средств")
    expect(tip).to_contain_text(f"эпизод с {episode['start']} по")
    if episode["ongoing"]:
        expect(tip).to_contain_text("по конец окна")
    expect(tip).to_contain_text(f"{episode['bars']} сесс.")
    expect(tip).to_contain_text("минимум эпизода")
    expect(tip.locator("span.k", has_text="свободный капитал")).to_have_count(1)
    expect(tip.locator("span.k", has_text="дефицит средств")).to_have_count(1)
    expect(tip.locator("span.k", has_text="минимум эпизода")).to_have_count(1)
    expect(tip.locator("b.loss")).to_have_count(1)
    assert "−-" not in (tip.text_content() or "")
    expect(tip).to_contain_text(page.evaluate("x=>fmt(x,2)", episode["min"]))
    hover_bar(2)
    expect(tip).to_contain_text("свободный капитал")
    assert "дефицит средств" not in (tip.text_content() or "")


def scenario(browser):
    with ui_only_trials(), temporary_root() as root:
        for name, builder, run, route in (
            ("windows", two_calendar_windows, run_windows, CAL_URL),
            ("funding", funding_fixture, run_funding, PAIR_URL),
            ("shortfall", shortfall_fixture, run_shortfall, PAIR_URL),
            ("liquid", pair_fixture, run_liquid_months, PAIR_URL),
        ):
            workspace = root / name
            workspace.mkdir()
            with (
                serve_fixture(workspace, builder) as url,
                page_session(browser, url, route) as page,
            ):
                run(page, url, workspace)


if __name__ == "__main__":
    from _harness import standalone

    standalone(scenario)
