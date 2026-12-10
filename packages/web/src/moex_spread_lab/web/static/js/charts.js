import {
  CHART_PANE_ORDINAL_FREE_WITH_FUNDING,
  CHART_PANE_ORDINAL_FREE_WITHOUT_FUNDING,
  CHART_PANE_ORDINAL_WITHOUT_FUNDING,
  CHART_PANE_ORDINAL_WITH_FUNDING,
  CHART_PANE_STRETCH_COMPACT,
  CHART_PANE_STRETCH_CUMULATIVE,
  CHART_PANE_STRETCH_RAW_SPREAD,
  CHART_PANE_STRETCH_SPREAD,
  CHART_STAGE_MIN_HEIGHT_BASE_PX,
  CHART_STAGE_MIN_HEIGHT_PER_PANE_PX,
  TIP_CURSOR_OFFSET_X_PX,
  TIP_CURSOR_OFFSET_Y_PX,
  TIP_EDGE_MARGIN_PX,
  TIP_EDGE_MARGIN_Y_PX,
} from './constants.js';
/** Lightweight-charts orchestration: single-chart multi-pane layout, top toggle bar, series wiring and crosshair tooltip. */

import { $, COLORS, chartTime, cls, displayTime, el, escapeHtml, fmt, humanCost, minus, rub, signed } from './dom.js';
import { buildFreeSeries, indexUnderwaterEpisodes } from './free-capital.js';
import { NORM_PANEL, applyNormHint, spreadDisplayValues } from './normalizations.js';
import { isIntraday, legPrice, state } from './state.js';
import {
  attachPaneChrome,
  buildMarkers,
  buildPaneToggleBar,
  buildSeries,
  chartOpts,
  markValidationStart,
  paneScaleMargins,
  tradeExitFills,
} from './chart-series.js';

export { applyNormHint };

export function ledgerIndex() {
  const m = {};
  for (const row of state.payload.ledger) m[row.date] = row;
  return m;
}

export function destroyCharts() {
  for (const c of state.charts.splice(0)) {
    try {
      c.remove();
    } catch (_) {}
  }
  state.markersApis.length = 0;
}

export function fitChartsToVisibleArea() {
  const snapshot = state.charts.slice();
  return new Promise(resolve =>
    requestAnimationFrame(() =>
      requestAnimationFrame(() => {
        if (snapshot.length === state.charts.length && snapshot.every((chart, idx) => state.charts[idx] === chart)) {
          for (const chart of snapshot) {
            try {
              chart.timeScale().fitContent();
            } catch (_) {}
          }
        }
        resolve();
      }),
    ),
  );
}

export function applySelectionToRows() {
  const sel = state.selectedTrade == null ? null : state.payload.trades.find(t => t.number === state.selectedTrade);
  const selectedDates = sel
    ? new Set([sel.entry.date, ...tradeExitFills(sel).map(fill => fill.date)])
    : new Set();
  document.querySelectorAll('#ledger-table tbody tr').forEach(tr => {
    tr.classList.toggle('sel', selectedDates.has(tr.dataset.dateKey));
  });
}

export function refreshSelection() {
  for (const apiObj of state.markersApis) apiObj.setMarkers(buildMarkers());
  applySelectionToRows();
}

export function buildCharts() {
  const LWC = window.LightweightCharts;
  const root = $('charts');
  const tip = $('tip');
  destroyCharts();
  tip.style.display = 'none';
  root.replaceChildren();

  const S = state.payload.series;
  const L = ledgerIndex();
  const normMode = $('norm')?.value || 'raw';
  const specs = buildPaneSpecs(S, L, normMode);
  if (!specs.some(s => state.expandedPanes.has(s.key))) state.expandedPanes.add('h-spread');

  const stage = el('div', 'chart-stage');
  let signalLevels = {};
  let syncLeftScale = () => {};
  let refreshValidationLine = () => {};
  const syncStageMinHeight = () => {
    const visibleCount = specs.filter(s => (s.pane ? s.pane.visible() : state.expandedPanes.has(s.key))).length;
    stage.style.minHeight = `${Math.max(CHART_STAGE_MIN_HEIGHT_BASE_PX, visibleCount * CHART_STAGE_MIN_HEIGHT_PER_PANE_PX)}px`;
  };
  const { bar, sync: syncToggleBar } = buildPaneToggleBar(specs, spec => {
    spec.pane.setVisible(!spec.pane.visible());
    if (spec.pane.visible()) {
      state.expandedPanes.add(spec.key);
      mountSpecChrome(spec, signalLevels);
    } else {
      state.expandedPanes.delete(spec.key);
    }
    syncStageMinHeight();
    syncLeftScale();
    syncToggleBar();
    refreshValidationLine();
  });
  syncStageMinHeight();
  root.append(bar, stage, tip);

  const chart = LWC.createChart(stage, chartOpts({ leftScaleVisible: state.expandedPanes.has('h-cum') }));
  state.charts.push(chart);

  const byKey = new Map();
  specs.forEach((spec, idx) => {
    const pane = idx === 0 ? chart.panes()[0] : chart.addPane(true);
    pane.setPreserveEmptyPane(true);
    pane.setStretchFactor(spec.stretch);
    spec.pane = pane;
    byKey.set(spec.key, spec);
  });

  indexUnderwaterEpisodes();
  const hasLast = S.some(r => r.spread_last_trade_rel != null);
  const calendarProxy = state.universe === 'calendar_native' && state.payload.window?.price_source === 'synthetic_leg_proxy';
  const built = buildSeries({
    LWC,
    S,
    L,
    nearPane: byKey.get('h-near').pane,
    farPane: byKey.get('h-far').pane,
    rawSpreadPane: byKey.get('h-spread-raw').pane,
    spreadPane: byKey.get('h-spread').pane,
    volPane: byKey.get('h-vol').pane,
    fundPane: byKey.get('h-fund')?.pane ?? null,
    cumPane: byKey.get('h-cum').pane,
    hasLast,
    showLast: normMode === 'raw' && hasLast,
    calendarProxy,
  });
  signalLevels = built.signalLevels;
  buildFreeSeries({ LWC, freePane: byKey.get('h-free')?.pane ?? null });

  const cumPane = byKey.get('h-cum').pane;
  syncLeftScale = () => {
    const showLeft = cumPane.visible();
    chart.applyOptions({ leftPriceScale: { visible: showLeft } });
    cumPane.priceScale('left').applyOptions({ visible: showLeft, scaleMargins: paneScaleMargins() });
  };
  for (const spec of specs) {
    if (!state.expandedPanes.has(spec.key)) spec.pane.setVisible(false);
  }
  syncLeftScale();
  const mountAll = () => specs.forEach(spec => mountSpecChrome(spec, signalLevels));
  mountAll();
  syncToggleBar();
  requestAnimationFrame(mountAll);

  refreshValidationLine = markValidationStart(chart, stage, state.payload.evaluation.periods.validation?.[0]);

  const markers = buildMarkers();
  state.markersApis.push(
    LWC.createSeriesMarkers(built.rawSpreadSeries, markers),
    LWC.createSeriesMarkers(built.spreadSeries, markers),
  );

  const seriesByTime = new Map(S.map((r, i) => [chartTime(r.date), { r, i }]));
  const eventsByDate = indexEventsByDate();
  const spreadPanes = new Set([byKey.get('h-spread-raw').pane.paneIndex(), byKey.get('h-spread').pane.paneIndex()]);
  chart.subscribeClick(param => {
    if (param.paneIndex != null && !spreadPanes.has(param.paneIndex)) return;
    const day = param.time == null ? null : seriesByTime.get(param.time)?.r.date;
    const hits = day ? [...new Set(eventsByDate[day]?.map(e => e.t))] : [];
    if (!hits.length) return;
    state.dayClick = state.dayClick.day === day ? { day, index: (state.dayClick.index + 1) % hits.length } : { day, index: 0 };
    state.selectedTrade = hits[state.dayClick.index].number;
    refreshSelection();
  });

  bindCrosshairTooltip({ root, stage, chart, tipDiv: tip, L, seriesByTime, eventsByDate });
  return fitChartsToVisibleArea();
}

function mountSpecChrome(spec, signalLevels) {
  const tr = attachPaneChrome(spec.pane, spec);
  if (spec.key === 'h-spread-raw' && tr) {
    tr._signalLevels = signalLevels;
    tr.dataset.signalLines = String(Object.keys(signalLevels).length);
  }
}

function indexEventsByDate() {
  const eventsByDate = {};
  for (const t of state.payload.trades) {
    (eventsByDate[t.entry.date] ||= []).push({ kind: 'ENTRY', t, leg: t.entry, quantity: t.quantity });
    for (const fill of tradeExitFills(t)) {
      (eventsByDate[fill.date] ||= []).push({
        kind: fill.executed === false ? 'TERMINAL' : fill.kind === 'partial' ? 'PARTIAL_EXIT' : 'EXIT',
        t,
        leg: fill,
        quantity: fill.quantity ?? t.quantity,
      });
    }
  }
  return eventsByDate;
}

function buildPaneSpecs(S, L, normMode) {
  const nearName = state.payload.instrument?.near ?? state.payload.window?.near ?? '';
  const farName = state.payload.instrument?.far ?? state.payload.window?.far ?? '';
  const hasLast = S.some(r => r.spread_last_trade_rel != null);
  const showLast = normMode === 'raw' && hasLast;
  const calendarProxy = state.universe === 'calendar_native' && state.payload.window?.price_source === 'synthetic_leg_proxy';
  const volTagline =
    state.universe === 'pair_screen' || calendarProxy
      ? 'min(ближняя, дальняя) — синхронные ноги / proxy'
      : 'нативный инструмент спреда';
  const showFunding = S.some(r => r.funding_rub != null) || state.payload.ledger.some(r => r.funding_rub != null);
  const totalFunding = showFunding ? state.payload.ledger.reduce((acc, r) => acc + (r.funding_rub ?? 0), 0) : null;
  const cumNo = showFunding ? CHART_PANE_ORDINAL_WITH_FUNDING : CHART_PANE_ORDINAL_WITHOUT_FUNDING;
  const hasFreeCash = state.payload.ledger.some(r => r.free_cash_rub != null);
  const freeNo = showFunding ? CHART_PANE_ORDINAL_FREE_WITH_FUNDING : CHART_PANE_ORDINAL_FREE_WITHOUT_FUNDING;
  const specs = [
    {
      key: 'h-near',
      chipLabel: '1 · Ближняя',
      title: '1 · БЛИЖНЯЯ НОГА — ' + nearName,
      legend: [['ближняя нога', COLORS.near]],
      stretch: CHART_PANE_STRETCH_COMPACT,
    },
    {
      key: 'h-far',
      chipLabel: '2 · Дальняя',
      title: '2 · ДАЛЬНЯЯ НОГА — ' + farName,
      legend: [['дальняя нога', COLORS.far]],
      stretch: CHART_PANE_STRETCH_COMPACT,
    },
    {
      key: 'h-spread-raw',
      chipLabel: '3 · Спред %',
      title: '3 · СПРЕД (ненормализованный)',
      tagline: '% от дальней ноги',
      note: state.payload.signal_levels?.note || '',
      legend: [['расчётный', COLORS.spread]]
        .concat(hasLast ? [['последняя сделка', '#88a1b5']] : [])
        .concat(
          state.payload.signal_levels?.kind === 'entry_bands' && S.some(r => r.buy_level_rel != null)
            ? [
                ['порог покупки', '#65adf1'],
                ['порог продажи', '#f0a36d'],
              ]
            : [],
        ),
      stretch: CHART_PANE_STRETCH_RAW_SPREAD,
    },
    {
      key: 'h-spread',
      chipLabel: '4 · Сделки',
      title: '4 · СПРЕД — входы и выходы',
      tagline: NORM_PANEL[normMode] || null,
      legend: [['расчётный', COLORS.spread]].concat(showLast ? [['последняя сделка', '#88a1b5']] : []),
      stretch: CHART_PANE_STRETCH_SPREAD,
    },
    {
      key: 'h-vol',
      chipLabel: '5 · Объём',
      title: isIntraday(state.payload.selection?.timeframe) ? '5 · ОБЪЁМ за бар' : '5 · ОБЪЁМ за день',
      tagline: volTagline,
      legend: [['объём', COLORS.vol]],
      stretch: CHART_PANE_STRETCH_COMPACT,
    },
  ];
  if (showFunding) {
    specs.push({
      key: 'h-fund',
      chipLabel: '6 · Фандинг',
      title: '6 · ФАНДИНГ: начислено (+) / списано (−)',
      tagline: `по удерживаемой позиции · нетто ${rub(totalFunding, 2)}`,
      legend: [['фондирование', COLORS.fund]],
      stretch: CHART_PANE_STRETCH_COMPACT,
    });
  }
  specs.push({
    key: 'h-cum',
    chipLabel: `${cumNo} · Кумулятив`,
    title: `${cumNo} · КУМУЛЯТИВНЫЙ НЕТТО — ₽ после издержек`,
    tagline: 'просадка от текущего пика — по левой оси',
    legend: [
      ['кумулятив', COLORS.spread],
      ['просадка', COLORS.warn],
    ],
    stretch: CHART_PANE_STRETCH_CUMULATIVE,
  });
  if (hasFreeCash) {
    specs.push({
      key: 'h-free',
      chipLabel: `${freeNo} · Своб. капитал`,
      title: `${freeNo} · СВОБОДНЫЙ КАПИТАЛ — ₽ сверх ГО`,
      tagline: 'ниже нуля — дефицит средств',
      legend: [['свободный капитал', COLORS.spread]],
      stretch: CHART_PANE_STRETCH_COMPACT,
    });
  }
  return specs;
}

function bindCrosshairTooltip({ root, stage, chart, tipDiv, L, seriesByTime, eventsByDate }) {
  stage.addEventListener('mouseleave', () => {
    tipDiv.style.display = 'none';
  });
  chart.subscribeCrosshairMove(param => {
    const day = param.time;
    const pt = param.point;
    const entry = !day || !pt || pt.x < 0 || pt.y < 0 ? null : seriesByTime.get(day);
    if (!entry) {
      tipDiv.style.display = 'none';
      return;
    }
    tipDiv.innerHTML = tipHtml(entry.r, L[entry.r.date], entry.i, eventsByDate[entry.r.date] || []);
    tipDiv.style.display = 'block';
    const rootRect = root.getBoundingClientRect();
    const pane = chart.panes()[param.paneIndex ?? 0] || chart.panes().find(p => p.visible());
    const plotRect = pane?.getHTMLElement()?.children[1]?.getBoundingClientRect() || stage.getBoundingClientRect();
    const anchorX = plotRect.left - rootRect.left + pt.x;
    const anchorY = plotRect.top - rootRect.top + root.scrollTop + pt.y;
    let left = anchorX + TIP_CURSOR_OFFSET_X_PX;
    let top = anchorY + TIP_CURSOR_OFFSET_Y_PX;
    if (left + tipDiv.offsetWidth > rootRect.width - TIP_EDGE_MARGIN_PX) {
      left = Math.max(TIP_EDGE_MARGIN_PX, anchorX - tipDiv.offsetWidth - TIP_CURSOR_OFFSET_X_PX);
    }
    const minTop = root.scrollTop + TIP_EDGE_MARGIN_Y_PX;
    const maxTop = Math.max(minTop, root.scrollTop + rootRect.height - tipDiv.offsetHeight - TIP_EDGE_MARGIN_Y_PX);
    top = Math.min(Math.max(minTop, top), maxTop);
    tipDiv.style.left = `${left}px`;
    tipDiv.style.top = `${top}px`;
  });
}

/* Crosshair tooltip body: one series point plus every entry/exit event on that date. */

function tipHtml(s, l, i, dayEvents) {
  let h = `<b>${displayTime(s.date)}</b>${s.days_to_near_expiry != null ? ` <span class=\"k\">· ${s.days_to_near_expiry}д до экспирации ближней</span>` : ''}<hr>`;
  h += `<span class=\"k\">ближняя</span> ${legPrice(s.near)} <span class=\"k\">(откр. ${legPrice(s.near_open)}, объём ${fmt(s.near_volume)})</span><br><span class=\"k\">дальняя</span> ${legPrice(s.far)} <span class=\"k\">(откр. ${legPrice(s.far_open)}, объём ${fmt(s.far_volume)})</span><br>`;
  h += `<span class=\"k\">спред</span> <b>${s.spread_rel != null ? fmt(s.spread_rel, 2) + '%' : '—'}</b> <span class=\"k\">(абс. ${legPrice(s.spread)}${s.spread_open_rel != null ? ` · откр. ${fmt(s.spread_open_rel, 2)}%` : ''}${s.spread_last_trade_rel != null ? ` · посл. ${fmt(s.spread_last_trade_rel, 2)}%` : ''})</span><br>`;
  const nmode = $('norm')?.value || 'raw';
  if (nmode !== 'raw') {
    const v = i == null ? null : spreadDisplayValues(state.payload.series)[i];
    const unit = { stoch20: '%', rz20: 'σ', ewma10: 'σ', mad20: 'σ', garch: 'σ', kalman: 'σ' }[nmode] || 'pp';
    h += `<span class=\"k\">нормализован · ${NORM_PANEL[nmode] || nmode}</span> ${v == null ? '—' : fmt(v, 2)}${unit === 'pp' ? '%' : unit}<br>`;
  }
  h += `<span class=\"k\">${escapeHtml(isIntraday(s.timeframe) ? 'объём за бар' : 'объём за день')}</span> ближняя ${fmt(s.near_volume)} · дальняя ${fmt(s.far_volume)}${s.spread_volume != null ? ` · спред ${fmt(s.spread_volume)}${s.spread_trades != null ? ' за ' + fmt(s.spread_trades) + ' сделок' : ''}` : ''}`;
  if (s.buy_level_rel != null) {
    h += `<br><span class=\"k\">Порог покупки / продажи</span> ${fmt(s.buy_level_rel, 3)}% / ${fmt(s.sell_level_rel, 3)}% · на закрытии сигнального бара`;
  }
  if (s.funding_rub != null) {
    h += `<br><span class=\"k\">фандинг: ${s.funding_rub >= 0 ? 'начислено' : 'списано'}</span> ${signed(s.funding_rub)} ₽`;
  }
  if (s.signal_z != null) h += `<br><span class=\"k\">сигнал z</span> ${fmt(s.signal_z, 2)}`;
  if (s.dev_pp != null) h += `<br><span class=\"k\">имплицитная ставка − RUONIA</span> ${fmt(s.dev_pp, 2)} pp`;
  if (s.ruonia_rate_date) h += `<br><span class=\"k\">RUONIA as-of</span> ${s.ruonia_rate_date} · ${fmt(s.ruonia_rate_pct, 2)}%`;
  if (l) {
    h += `<hr><span class=\"k\">позиция</span> ${l.position > 0 ? 'лонг' : l.position < 0 ? 'шорт' : 'флэт'}${l.quantity ? ` · ${l.quantity} контр.` : ''} · <span class=\"k\">${isIntraday(s.timeframe) ? 'результат бара' : 'результат дня'}</span> ${rub(l.mark_pnl_rub, 2)} · <span class=\"k\">издержки</span> ${minus(l.costs_rub, 2)} ₽${l.funding_rub != null ? ` · <span class=\"k\">фондирование</span> ${signed(l.funding_rub)} ₽` : ''} · <span class=\"k\">кумулятивно</span> <b class=\"${cls(l.cumulative_net_rub)}\">${rub(l.cumulative_net_rub, 2)}</b>${state.drawdownByDate[s.date] != null ? ` · <span class=\"k\">просадка</span> <b class=\"warn\">${minus(state.drawdownByDate[s.date], 2)} ₽</b>` : ''}`;
  }
  if (l?.free_cash_rub != null) {
    h += `<br><span class=\"k\">свободный капитал</span> <b class=\"${cls(l.free_cash_rub)}\">${rub(l.free_cash_rub, 2)}</b>`;
    const ep = state.underwaterByDate?.[s.date];
    if (ep) {
      const unit = isIntraday(state.payload.selection?.timeframe) ? 'бар.' : 'сесс.';
      const until = ep.ongoing ? 'конец окна' : displayTime(ep.end);
      h += `<br><span class=\"k\">дефицит средств</span> эпизод с ${displayTime(ep.start)} по ${until} · ${ep.dates.length} ${unit}${ep.spanDays > 0 ? ` · ${ep.spanDays} дн. календ.` : ''}${ep.recovery ? ` · восстановлено ${displayTime(ep.recovery)}` : ''}<br><span class=\"k\">минимум эпизода</span> <b class=\"loss\">${minus(ep.minFreeRub, 2)} ₽</b> · ${displayTime(ep.minFreeDate)}`;
    }
  }
  for (const { kind, t, leg: eventLeg, quantity } of dayEvents) {
    const isEntry = kind === 'ENTRY';
    const leg = eventLeg || (isEntry ? t.entry : t.exit);
    const label = isEntry ? 'ВХОД' : kind === 'PARTIAL_EXIT' ? 'ЧАСТИЧНЫЙ ВЫХОД' : kind === 'TERMINAL' ? 'ОТМЕТКА ОСТАТКА' : 'ВЫХОД';
    const fees = Object.entries(leg.costs || {})
      .filter(([, v]) => v)
      .map(([k, v]) => `${escapeHtml(humanCost(k))} ${fmt(v, 2)} ₽`)
      .join(', ');
    h += `<hr><b>#${t.number} ${label}</b> ${t.side === 'long_spread' ? 'покупка ближней / продажа дальней' : 'продажа ближней / покупка дальней'} · контрактов: ${quantity}${kind === 'TERMINAL' ? ' · неисполняемая отметка' : ''}<br><span class=\"k\">исполнение спреда</span> <b>${legPrice(leg.spread_fill)}</b> · <span class=\"k\">ноги</span> ${legPrice(leg.near_price)} / ${legPrice(leg.far_price)}<br><span class=\"k\">${escapeHtml(isIntraday(state.payload.selection?.timeframe) ? 'объём за бар' : 'объём за день')}</span> ближняя ${fmt(leg.near_volume)} · дальняя ${fmt(leg.far_volume)}${leg.spread_volume != null ? ` · спред ${fmt(leg.spread_volume)}` : ''}<br><span class=\"k\">комиссии этого заполнения</span> ${fees || '—'}`;
    if (!isEntry) {
      h += `<br><span class=\"k\">остаток после заполнения</span> ${leg.remaining_quantity ?? 0} контр. · <span class=\"k\">результат всей сделки</span> гросс ${rub(t.gross_rub, 2)} · нетто <b class=\"${cls(t.net_rub)}\">${rub(t.net_rub, 2)}</b>`;
    }
  }
  return h;
}
