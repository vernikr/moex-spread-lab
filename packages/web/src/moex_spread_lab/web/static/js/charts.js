import {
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

import { $, appendTooltipLine, el } from './dom.js';
import { COLORS, chartTime, cls, displayTime, fmt, humanCost, minus, rub, signed } from './format.js';
import { buildFreeSeries, indexUnderwaterEpisodes } from './free-capital.js';
import { NORM_PANEL, applyNormHint, spreadDisplayValues } from './normalizations.js';
import { indexTradeEventsByDate } from './trade-events.js';
import { isIntraday, legPrice, state } from './state.js';
import {
  attachPaneChrome,
  buildMarkers,
  buildPaneToggleBar,
  buildSeries,
  chartOpts,
  markValidationStart,
  tradeExitFills,
} from './chart-series.js';

export { applyNormHint };

export function ledgerIndex() {
  const m = {};
  for (const row of state.payload.ledger) m[row.date] = row;
  return m;
}

export function destroyCharts() {
  const chart = state.chart;
  state.chart = null;
  state.markers = null;
  try {
    chart?.remove();
  } catch (_) {}
}

export function fitChartsToVisibleArea() {
  const chart = state.chart;
  return new Promise(resolve =>
    requestAnimationFrame(() =>
      requestAnimationFrame(() => {
        if (chart && state.chart === chart) {
          try {
            chart.timeScale().fitContent();
          } catch (_) {}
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
  for (const apiObj of Object.values(state.markers || {})) apiObj.setMarkers(buildMarkers());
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
  const hasLast = S.some(r => r.spread_last_trade_rel != null);
  const showLast = normMode === 'raw' && hasLast;
  const calendarProxy = state.universe === 'calendar_native' && state.payload.window?.price_source === 'synthetic_leg_proxy';
  const specs = buildPaneSpecs(S, normMode, { hasLast, showLast, calendarProxy });
  if (!specs.some(s => state.expandedPanes.has(s.key))) state.expandedPanes.add('h-spread');

  const stage = el('div', 'chart-stage');
  let signalLevels = {};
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
    syncToggleBar();
    refreshValidationLine();
  });
  syncStageMinHeight();
  root.append(bar, stage, tip);

  const chart = LWC.createChart(stage, chartOpts());
  state.chart = chart;

  const byKey = new Map();
  specs.forEach((spec, idx) => {
    const pane = idx === 0 ? chart.panes()[0] : chart.addPane(true);
    pane.setPreserveEmptyPane(true);
    pane.setStretchFactor(spec.stretch);
    spec.pane = pane;
    byKey.set(spec.key, spec);
  });

  indexUnderwaterEpisodes();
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
    drawdownPane: byKey.get('h-drawdown').pane,
    hasLast,
    showLast,
    calendarProxy,
  });
  signalLevels = built.signalLevels;
  buildFreeSeries({ LWC, freePane: byKey.get('h-free')?.pane ?? null });

  for (const spec of specs) {
    if (!state.expandedPanes.has(spec.key)) spec.pane.setVisible(false);
  }
  const mountAll = () => specs.forEach(spec => mountSpecChrome(spec, signalLevels));
  mountAll();
  syncToggleBar();
  requestAnimationFrame(mountAll);

  refreshValidationLine = markValidationStart(chart, stage, state.payload.evaluation.periods.validation?.[0]);

  const markers = buildMarkers();
  state.markers = {
    rawSpread: LWC.createSeriesMarkers(built.rawSpreadSeries, markers),
    spread: LWC.createSeriesMarkers(built.spreadSeries, markers),
  };

  const seriesByTime = new Map(S.map((r, i) => [chartTime(r.date), { r, i }]));
  const eventsByDate = indexTradeEventsByDate(state.payload.trades);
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

function buildPaneSpecs(S, normMode, { hasLast, showLast, calendarProxy }) {
  const nearName = state.payload.instrument?.near ?? state.payload.window?.near ?? '';
  const farName = state.payload.instrument?.far ?? state.payload.window?.far ?? '';
  const volTagline =
    state.universe === 'pair_screen' || calendarProxy
      ? 'min(ближняя, дальняя) — синхронные ноги / proxy'
      : 'нативный инструмент спреда';
  const showFunding = S.some(r => r.funding_rub != null) || state.payload.ledger.some(r => r.funding_rub != null);
  const totalFunding = showFunding ? state.payload.ledger.reduce((acc, r) => acc + (r.funding_rub ?? 0), 0) : null;
  const hasFreeCash = state.payload.ledger.some(r => r.free_cash_rub != null);
  const specs = [
    {
      key: 'h-near',
      chipLabel: 'Ближняя',
      title: 'БЛИЖНЯЯ НОГА — ' + nearName,
      legend: [['ближняя нога', COLORS.near]],
      stretch: CHART_PANE_STRETCH_COMPACT,
    },
    {
      key: 'h-far',
      chipLabel: 'Дальняя',
      title: 'ДАЛЬНЯЯ НОГА — ' + farName,
      legend: [['дальняя нога', COLORS.far]],
      stretch: CHART_PANE_STRETCH_COMPACT,
    },
    {
      key: 'h-spread-raw',
      chipLabel: 'Спред %',
      title: 'СПРЕД (ненормализованный)',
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
      chipLabel: 'Сделки',
      title: 'СПРЕД — входы и выходы',
      tagline: NORM_PANEL[normMode] || null,
      legend: [['расчётный', COLORS.spread]].concat(showLast ? [['последняя сделка', '#88a1b5']] : []),
      stretch: CHART_PANE_STRETCH_SPREAD,
    },
    {
      key: 'h-vol',
      chipLabel: 'Объём',
      title: isIntraday(state.payload.selection?.timeframe) ? 'ОБЪЁМ за бар' : 'ОБЪЁМ за день',
      tagline: volTagline,
      legend: [['объём', COLORS.vol]],
      stretch: CHART_PANE_STRETCH_COMPACT,
    },
  ];
  if (showFunding) {
    specs.push({
      key: 'h-fund',
      chipLabel: 'Фандинг',
      title: 'ФАНДИНГ: начислено (+) / списано (−)',
      tagline: `по удерживаемой позиции · нетто ${rub(totalFunding, 2)}`,
      legend: [['фондирование', COLORS.fund]],
      stretch: CHART_PANE_STRETCH_COMPACT,
    });
  }
  specs.push({
    key: 'h-cum',
    chipLabel: 'Кумулятив',
    title: 'КУМУЛЯТИВНЫЙ НЕТТО — ₽ после издержек',
    legend: [['кумулятив', COLORS.spread]],
    stretch: CHART_PANE_STRETCH_CUMULATIVE,
  });
  if (hasFreeCash) {
    specs.push({
      key: 'h-free',
      chipLabel: 'Своб. капитал',
      title: 'СВОБОДНЫЙ КАПИТАЛ — ₽ сверх ГО',
      tagline: 'ниже нуля — дефицит средств',
      legend: [['свободный капитал', COLORS.spread]],
      stretch: CHART_PANE_STRETCH_COMPACT,
    });
  }
  specs.push({
    key: 'h-drawdown',
    chipLabel: 'Просадка',
    title: 'ПРОСАДКА ОТ ТЕКУЩЕГО ПИКА — ₽',
    legend: [['просадка', COLORS.warn]],
    stretch: CHART_PANE_STRETCH_CUMULATIVE,
  });
  return specs.map((spec, i) => ({
    ...spec,
    chipLabel: `${i + 1} · ${spec.chipLabel}`,
    title: `${i + 1} · ${spec.title}`,
  }));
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
    tipDiv.replaceChildren(tooltipContent(entry.r, L[entry.r.date], entry.i, eventsByDate[entry.r.date] || []));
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

function tooltipContent(s, l, i, dayEvents) {
  const content = document.createDocumentFragment();
  const line = (...parts) => appendTooltipLine(content, ...parts);
  const key = text => el('span', 'k', text);
  const bold = (text, className = '') => el('b', className, text);
  const rule = () => content.append(el('hr'));

  line(
    bold(displayTime(s.date)),
    s.days_to_near_expiry != null ? ' ' : null,
    s.days_to_near_expiry != null ? key(`· ${s.days_to_near_expiry}д до экспирации ближней`) : null,
  );
  rule();
  line(key('ближняя'), ' ', legPrice(s.near), ' ', key(`(откр. ${legPrice(s.near_open)}, объём ${fmt(s.near_volume)})`));
  line(key('дальняя'), ' ', legPrice(s.far), ' ', key(`(откр. ${legPrice(s.far_open)}, объём ${fmt(s.far_volume)})`));
  line(
    key('спред'),
    ' ',
    bold(s.spread_rel != null ? `${fmt(s.spread_rel, 2)}%` : '—'),
    ' ',
    key(
      `(абс. ${legPrice(s.spread)}${s.spread_open_rel != null ? ` · откр. ${fmt(s.spread_open_rel, 2)}%` : ''}${s.spread_last_trade_rel != null ? ` · посл. ${fmt(s.spread_last_trade_rel, 2)}%` : ''})`,
    ),
  );
  const nmode = $('norm')?.value || 'raw';
  if (nmode !== 'raw') {
    const value = i == null ? null : spreadDisplayValues(state.payload.series)[i];
    const unit = { stoch20: '%', rz20: 'σ', ewma10: 'σ', mad20: 'σ', garch: 'σ', kalman: 'σ' }[nmode] || 'pp';
    line(
      key(`нормализован · ${NORM_PANEL[nmode] || nmode}`),
      ' ',
      value == null ? '—' : `${fmt(value, 2)}${unit === 'pp' ? '%' : unit}`,
    );
  }
  line(
    key(isIntraday(s.timeframe) ? 'объём за бар' : 'объём за день'),
    ` ближняя ${fmt(s.near_volume)} · дальняя ${fmt(s.far_volume)}${s.spread_volume != null ? ` · спред ${fmt(s.spread_volume)}${s.spread_trades != null ? ` за ${fmt(s.spread_trades)} сделок` : ''}` : ''}`,
  );
  if (s.buy_level_rel != null) {
    line(
      key('Порог покупки / продажи'),
      ` ${fmt(s.buy_level_rel, 3)}% / ${fmt(s.sell_level_rel, 3)}% · на закрытии сигнального бара`,
    );
  }
  if (s.funding_rub != null) {
    line(key(`фандинг: ${s.funding_rub >= 0 ? 'начислено' : 'списано'}`), ` ${signed(s.funding_rub)} ₽`);
  }
  if (s.signal_z != null) line(key('сигнал z'), ` ${fmt(s.signal_z, 2)}`);
  if (s.dev_pp != null) line(key('имплицитная ставка − RUONIA'), ` ${fmt(s.dev_pp, 2)} pp`);
  if (s.ruonia_rate_date) line(key('RUONIA as-of'), ` ${s.ruonia_rate_date} · ${fmt(s.ruonia_rate_pct, 2)}%`);
  if (l) {
    rule();
    line(
      key('позиция'),
      ` ${l.position > 0 ? 'лонг' : l.position < 0 ? 'шорт' : 'флэт'}${l.quantity ? ` · ${l.quantity} контр.` : ''} · `,
      key(isIntraday(s.timeframe) ? 'результат бара' : 'результат дня'),
      ` ${rub(l.mark_pnl_rub, 2)} · `,
      key('издержки'),
      ` ${minus(l.costs_rub, 2)} ₽${l.funding_rub != null ? ` · ` : ''}`,
      l.funding_rub != null ? key('фондирование') : null,
      l.funding_rub != null ? ` ${signed(l.funding_rub)} ₽` : null,
      ' · ',
      key('кумулятивно'),
      ' ',
      bold(rub(l.cumulative_net_rub, 2), cls(l.cumulative_net_rub)),
      state.drawdownByDate[s.date] != null ? ' · ' : null,
      state.drawdownByDate[s.date] != null ? key('просадка') : null,
      state.drawdownByDate[s.date] != null ? ' ' : null,
      state.drawdownByDate[s.date] != null ? bold(`${minus(state.drawdownByDate[s.date], 2)} ₽`, 'warn') : null,
    );
  }
  if (l?.free_cash_rub != null) {
    line(key('свободный капитал'), ' ', bold(rub(l.free_cash_rub, 2), cls(l.free_cash_rub)));
    const ep = state.underwaterByDate?.[s.date];
    if (ep) {
      const unit = isIntraday(state.payload.selection?.timeframe) ? 'бар.' : 'сесс.';
      const until = ep.ongoing ? 'конец окна' : displayTime(ep.end);
      line(
        key('дефицит средств'),
        ` эпизод с ${displayTime(ep.start)} по ${until} · ${ep.dates.length} ${unit}${ep.spanDays > 0 ? ` · ${ep.spanDays} дн. календ.` : ''}${ep.recovery ? ` · восстановлено ${displayTime(ep.recovery)}` : ''}`,
      );
      line(
        key('минимум эпизода'),
        ' ',
        bold(`${minus(ep.minFreeRub, 2)} ₽`, 'loss'),
        ` · ${displayTime(ep.minFreeDate)}`,
      );
    }
  }
  for (const { kind, t, leg: eventLeg, quantity } of dayEvents) {
    const isEntry = kind === 'ENTRY';
    const leg = eventLeg || (isEntry ? t.entry : t.exit);
    const label = isEntry ? 'ВХОД' : kind === 'PARTIAL_EXIT' ? 'ЧАСТИЧНЫЙ ВЫХОД' : kind === 'TERMINAL' ? 'ОТМЕТКА ОСТАТКА' : 'ВЫХОД';
    const fees = Object.entries(leg.costs || {})
      .filter(([, value]) => value)
      .map(([name, value]) => `${humanCost(name)} ${fmt(value, 2)} ₽`)
      .join(', ');
    rule();
    line(
      bold(`#${t.number} ${label}`),
      ` ${t.side === 'long_spread' ? 'покупка ближней / продажа дальней' : 'продажа ближней / покупка дальней'} · контрактов: ${quantity}${kind === 'TERMINAL' ? ' · неисполняемая отметка' : ''}`,
    );
    line(
      key('исполнение спреда'),
      ' ',
      bold(legPrice(leg.spread_fill)),
      ' · ',
      key('ноги'),
      ` ${legPrice(leg.near_price)} / ${legPrice(leg.far_price)}`,
    );
    line(
      key(isIntraday(state.payload.selection?.timeframe) ? 'объём за бар' : 'объём за день'),
      ` ближняя ${fmt(leg.near_volume)} · дальняя ${fmt(leg.far_volume)}${leg.spread_volume != null ? ` · спред ${fmt(leg.spread_volume)}` : ''}`,
    );
    line(key('комиссии этого заполнения'), ` ${fees || '—'}`);
    if (!isEntry) {
      line(
        key('остаток после заполнения'),
        ` ${leg.remaining_quantity ?? 0} контр. · `,
        key('результат всей сделки'),
        ` гросс ${rub(t.gross_rub, 2)} · нетто `,
        bold(rub(t.net_rub, 2), cls(t.net_rub)),
      );
    }
  }
  return content;
}
