import {
  AXIS_FONT_SIZE_PX,
  CHART_BORDER_COLOR,
  CHART_CROSSHAIR_HORZ_COLOR,
  CHART_CROSSHAIR_LABEL_BG,
  CHART_CROSSHAIR_VERT_COLOR,
  CHART_DRAWDOWN_ZERO_PRICE,
  CHART_FONT_COLOR,
  CHART_FUNDING_ZERO_PRICE,
  CHART_GRID_COLOR,
  CHART_LAST_TRADE_COLOR,
  CHART_LINE_STYLE_DASHED,
  CHART_LINE_STYLE_SOLID,
  CHART_LINE_WIDTH_MAIN,
  CHART_LINE_WIDTH_REFERENCE,
  CHART_MARKER_SIZE_DEFAULT,
  CHART_MARKER_SIZE_SELECTED,
  CHART_MIN_MOVE_ONE,
  CHART_PANE_BOTTOM_MARGIN,
  CHART_PANE_HEADER_TOP_MARGIN,
  CHART_PRECISION_ZERO,
  CHART_PRICE_FORMAT_CUSTOM,
  CHART_PRICE_FORMAT_PERCENT,
  CHART_PRICE_FORMAT_PRICE,
  CHART_PRICE_FORMAT_VOLUME,
  CHART_SEPARATOR_HOVER_COLOR,
  CHART_TICK_MARK_MONTH,
  CHART_TICK_MARK_YEAR,
  CHART_TIME_SCALE_RIGHT_OFFSET,
  CHART_TRADE_FLAT_COLOR,
  CHART_TRADE_LONG_DIRECTION,
  CHART_TRADE_LOSS_COLOR,
  CHART_TRADE_SHORT_DIRECTION,
  CHART_TRADE_WIN_COLOR,
  CHART_VOLUME_BASE_LEVEL,
  CHART_ZERO_LINE_COLOR,
  LEGEND_MIN_SERIES_FOR_TOGGLE,
} from './constants.js';

/** Lightweight-charts multi-pane options, pane overlays, validation marker, series builders and trade markers. */

import { COLORS, axisDateParts, axisDateText, chartTime, el, fmt, px, rub } from './dom.js';
import { spreadDisplayValues } from './normalizations.js';
import { isIntraday, legQuoteIsRuble, state } from './state.js';

export function tradeExitFills(t) {
  if (Array.isArray(t.exit_fills) && t.exit_fills.length) return t.exit_fills;
  return [{
    ...t.exit,
    quantity: t.quantity,
    remaining_quantity: t.open_at_end ? t.quantity : 0,
    kind: t.open_at_end ? 'terminal_mark' : 'final',
    executed: !t.open_at_end,
  }];
}

export function paneScaleMargins() {
  return { top: CHART_PANE_HEADER_TOP_MARGIN, bottom: CHART_PANE_BOTTOM_MARGIN };
}

/** Shared options for a single multi-pane chart instance. */
export function chartOpts({ leftScaleVisible = false } = {}) {
  return {
    layout: {
      background: { color: 'transparent' },
      textColor: CHART_FONT_COLOR,
      fontSize: AXIS_FONT_SIZE_PX,
      attributionLogo: false,
      panes: {
        enableResize: true,
        separatorColor: CHART_BORDER_COLOR,
        separatorHoverColor: CHART_SEPARATOR_HOVER_COLOR,
      },
    },
    grid: { vertLines: { color: CHART_GRID_COLOR }, horzLines: { color: CHART_GRID_COLOR } },
    crosshair: {
      vertLine: {
        color: CHART_CROSSHAIR_VERT_COLOR,
        width: CHART_LINE_WIDTH_REFERENCE,
        style: CHART_LINE_STYLE_DASHED,
        labelBackgroundColor: CHART_CROSSHAIR_LABEL_BG,
      },
      horzLine: {
        color: CHART_CROSSHAIR_HORZ_COLOR,
        width: CHART_LINE_WIDTH_REFERENCE,
        style: CHART_LINE_STYLE_DASHED,
        labelBackgroundColor: CHART_CROSSHAIR_LABEL_BG,
      },
    },
    handleScroll: { mouseWheel: false, pressedMouseMove: true, horzTouchDrag: true, vertTouchDrag: true },
    handleScale: { mouseWheel: false },
    timeScale: {
      borderColor: CHART_BORDER_COLOR,
      rightOffset: CHART_TIME_SCALE_RIGHT_OFFSET,
      timeVisible: false,
      secondsVisible: false,
      tickMarkFormatter: (time, type) => {
        const p = axisDateParts(time);
        if (!p) return null;
        return type === CHART_TICK_MARK_YEAR
          ? p.year
          : type === CHART_TICK_MARK_MONTH
            ? p.month + '.' + p.year
            : p.day + '.' + p.month;
      },
    },
    leftPriceScale: {
      visible: leftScaleVisible,
      borderColor: CHART_BORDER_COLOR,
      scaleMargins: paneScaleMargins(),
    },
    rightPriceScale: {
      visible: true,
      borderColor: CHART_BORDER_COLOR,
      scaleMargins: paneScaleMargins(),
    },
    autoSize: true,
    localization: { locale: 'ru-RU', timeFormatter: time => axisDateText(time) ?? String(time) },
  };
}

export function buildPaneHeader({ title, tagline, legend, note }) {
  const head = el('div', 'pane-overlay');
  if (note) head.title = note;
  const left = el('span', 'pane-overlay-title');
  left.append(el('b', '', title));
  if (tagline) left.append(el('span', 'tagline', ' · ' + tagline));
  head.append(left);
  if (legend?.length > LEGEND_MIN_SERIES_FOR_TOGGLE) {
    const lg = el('span', 'legend');
    for (const [label, color] of legend) {
      const s = el('span');
      const i = el('i');
      i.style.cssText = `display:inline-block;width:14px;height:3px;border-radius:2px;background:${color};margin-right:5px;vertical-align:middle`;
      s.append(i, label);
      lg.append(s);
    }
    head.append(lg);
  }
  return head;
}

export function attachPaneChrome(pane, spec) {
  pane.priceScale('right').applyOptions({ scaleMargins: paneScaleMargins() });
  const tr = pane.getHTMLElement();
  if (!tr) return null;
  tr.id = 'chart-' + spec.key;
  const plotCell = tr.children[1];
  if (plotCell && !plotCell.querySelector(':scope > .pane-overlay')) {
    plotCell.append(buildPaneHeader(spec));
  }
  return tr;
}

export function buildPaneToggleBar(specs, onToggle) {
  const bar = el('div', 'pane-toolbar');
  bar.setAttribute('role', 'toolbar');
  bar.setAttribute('aria-label', 'Панели графика');
  const buttons = new Map();
  for (const spec of specs) {
    const btn = el('button', 'pane-toggle', spec.chipLabel);
    btn.type = 'button';
    btn.dataset.pane = spec.key;
    btn.setAttribute('aria-controls', 'chart-' + spec.key);
    btn.addEventListener('click', () => onToggle(spec));
    bar.append(btn);
    buttons.set(spec.key, btn);
  }
  const sync = () => {
    const visibleSpecs = specs.filter(s => s.pane.visible());
    for (const spec of specs) {
      const btn = buttons.get(spec.key);
      const vis = spec.pane.visible();
      const locked = vis && visibleSpecs.length <= 1;
      btn.setAttribute('aria-expanded', String(vis));
      btn.setAttribute('aria-pressed', String(vis));
      btn.setAttribute('aria-label', `${vis ? 'Скрыть' : 'Показать'} ${spec.title}`);
      btn.disabled = locked;
    }
  };
  return { bar, sync };
}

export function buildMarkers() {
  const m = [];
  for (const t of state.payload.trades) {
    const dir = t.side === 'long_spread' ? CHART_TRADE_LONG_DIRECTION : CHART_TRADE_SHORT_DIRECTION;
    const sel = t.number === state.selectedTrade;
    const size = sel ? CHART_MARKER_SIZE_SELECTED : CHART_MARKER_SIZE_DEFAULT;
    m.push({
      time: chartTime(t.entry.date),
      position: dir > 0 ? 'belowBar' : 'aboveBar',
      color: sel ? '#ffffff' : COLORS.entry,
      shape: dir > 0 ? 'arrowUp' : 'arrowDown',
      text: `#${t.number} ${dir > 0 ? 'ПОК' : 'ПРОД'} · ${t.quantity}@${t.entry.spread_fill_rel != null ? fmt(t.entry.spread_fill_rel, 2) + '%' : px(t.entry.spread_fill)}`,
      size,
    });
    for (const fill of tradeExitFills(t)) {
      const quantity = fill.quantity ?? t.quantity;
      const text = fill.executed === false
        ? `#${t.number} ОСТАТОК ${quantity} · отметка`
        : fill.kind === 'partial'
          ? `#${t.number} Ч.ВЫХ ${quantity} · ост. ${fill.remaining_quantity}`
          : `#${t.number} ВЫХ ${quantity} · ${rub(t.net_rub)}`;
      m.push({
        time: chartTime(fill.date),
        position: dir > 0 ? 'aboveBar' : 'belowBar',
        color: markerColor(t, sel, fill),
        shape: fill.kind === 'partial' ? 'square' : 'circle',
        text,
        size,
      });
    }
  }
  m.sort((a, b) => (a.time < b.time ? -1 : a.time > b.time ? 1 : 0));
  return m;
}

export function buildSeries({
  LWC,
  S,
  L,
  nearPane,
  farPane,
  rawSpreadPane,
  spreadPane,
  volPane,
  fundPane,
  cumPane,
  hasLast,
  showLast,
  calendarProxy,
}) {
  const lineSeries = (pane, color, width = CHART_LINE_WIDTH_MAIN, dashed = false, priceFormat = null) =>
    pane.addSeries(LWC.LineSeries, {
      color,
      lineWidth: width,
      lineStyle: dashed ? CHART_LINE_STYLE_DASHED : CHART_LINE_STYLE_SOLID,
      priceLineVisible: false,
      lastValueVisible: false,
      crosshairMarkerVisible: true,
      ...(priceFormat ? { priceFormat } : {}),
    });
  const axisRub = v => (Number.isFinite(v) ? Math.round(v) + ' ₽' : '—');
  const legPriceFormat = legQuoteIsRuble()
    ? { type: CHART_PRICE_FORMAT_CUSTOM, formatter: axisRub, minMove: CHART_MIN_MOVE_ONE }
    : { type: CHART_PRICE_FORMAT_PRICE, precision: CHART_PRECISION_ZERO, minMove: CHART_MIN_MOVE_ONE };
  const nearSeries = lineSeries(nearPane, COLORS.near, CHART_LINE_WIDTH_MAIN, false, legPriceFormat);
  const farSeries = lineSeries(farPane, COLORS.far, CHART_LINE_WIDTH_MAIN, false, legPriceFormat);
  nearSeries.setData(S.map(r => ({ time: chartTime(r.date), value: r.near })));
  farSeries.setData(S.map(r => ({ time: chartTime(r.date), value: r.far })));

  const rawSpreadFormat = {
    type: CHART_PRICE_FORMAT_PERCENT,
    precision: CHART_PRECISION_ZERO,
    minMove: CHART_MIN_MOVE_ONE,
  };
  const rawSpreadSeries = lineSeries(rawSpreadPane, COLORS.spread, CHART_LINE_WIDTH_MAIN, false, rawSpreadFormat);
  const sRaw = spreadDisplayValues(S, 'raw');
  rawSpreadSeries.setData(S.map((r, i) => (sRaw[i] != null ? { time: chartTime(r.date), value: sRaw[i] } : { time: chartTime(r.date) })));
  const signalLevels = {};
  for (const [name, key, color] of [
    ['buy', 'buy_level_rel', '#65adf1'],
    ['sell', 'sell_level_rel', '#f0a36d'],
  ]) {
    if (S.some(r => r[key] != null)) {
      const line = lineSeries(rawSpreadPane, color, CHART_LINE_WIDTH_REFERENCE, false, rawSpreadFormat);
      line.setData(S.map(r => (r[key] != null ? { time: chartTime(r.date), value: r[key] } : { time: chartTime(r.date) })));
      signalLevels[name] = line;
    }
  }
  if (hasLast) {
    const rawLt = lineSeries(rawSpreadPane, CHART_LAST_TRADE_COLOR, CHART_LINE_WIDTH_REFERENCE, true, rawSpreadFormat);
    rawLt.setData(S.map(r => (r.spread_last_trade_rel != null ? { time: chartTime(r.date), value: r.spread_last_trade_rel } : { time: chartTime(r.date) })));
  }

  const spreadDisplayFormat = {
    type: CHART_PRICE_FORMAT_PRICE,
    precision: CHART_PRECISION_ZERO,
    minMove: CHART_MIN_MOVE_ONE,
  };
  const spreadSeries = lineSeries(spreadPane, COLORS.spread, CHART_LINE_WIDTH_MAIN, false, spreadDisplayFormat);
  const sDisp = spreadDisplayValues(S);
  spreadSeries.setData(S.map((r, i) => (sDisp[i] != null ? { time: chartTime(r.date), value: sDisp[i] } : { time: chartTime(r.date) })));
  if (showLast) {
    const lt = lineSeries(spreadPane, CHART_LAST_TRADE_COLOR, CHART_LINE_WIDTH_REFERENCE, true, spreadDisplayFormat);
    lt.setData(S.map(r => (r.spread_last_trade_rel != null ? { time: chartTime(r.date), value: r.spread_last_trade_rel } : { time: chartTime(r.date) })));
  }

  const volumeOf = r => (state.universe === 'pair_screen' || calendarProxy ? Math.min(r.near_volume ?? 0, r.far_volume ?? 0) : r.spread_volume) ?? 0;
  const volSeries = volPane.addSeries(LWC.HistogramSeries, {
    priceFormat: {
      type: CHART_PRICE_FORMAT_VOLUME,
      precision: CHART_PRECISION_ZERO,
      minMove: CHART_MIN_MOVE_ONE,
    },
    priceLineVisible: false,
    lastValueVisible: false,
  });
  volSeries.setData(
    S.map(r => ({
      time: chartTime(r.date),
      value: volumeOf(r),
      color: (L[r.date]?.mark_pnl_rub ?? 0) >= 0 ? CHART_TRADE_WIN_COLOR : CHART_TRADE_LOSS_COLOR,
    })),
  );
  const rule = state.payload.window.min_daily_volume_rule;
  if (rule != null && !isIntraday(state.payload.selection?.timeframe)) {
    volSeries.createPriceLine({
      price: rule,
      color: COLORS.loss,
      lineStyle: CHART_LINE_STYLE_DASHED,
      lineWidth: CHART_LINE_WIDTH_REFERENCE,
      axisLabelVisible: true,
      title: 'правило',
    });
  }

  let fundSeries = null;
  if (fundPane) {
    fundSeries = fundPane.addSeries(LWC.HistogramSeries, {
      priceLineVisible: false,
      lastValueVisible: false,
      base: CHART_VOLUME_BASE_LEVEL,
      priceFormat: {
        type: CHART_PRICE_FORMAT_CUSTOM,
        formatter: axisRub,
        minMove: CHART_MIN_MOVE_ONE,
      },
    });
    fundSeries.setData(
      S.map(r => (r.funding_rub != null ? { time: chartTime(r.date), value: r.funding_rub, color: r.funding_rub >= 0 ? CHART_TRADE_WIN_COLOR : CHART_TRADE_LOSS_COLOR } : { time: chartTime(r.date) })),
    );
    fundSeries.createPriceLine({
      price: CHART_FUNDING_ZERO_PRICE,
      color: CHART_ZERO_LINE_COLOR,
      lineStyle: CHART_LINE_STYLE_SOLID,
      lineWidth: CHART_LINE_WIDTH_REFERENCE,
      axisLabelVisible: false,
    });
  }

  const cumSeries = cumPane.addSeries(LWC.LineSeries, {
    color: COLORS.spread,
    lineWidth: CHART_LINE_WIDTH_MAIN,
    priceLineVisible: false,
    lastValueVisible: false,
    priceFormat: {
      type: CHART_PRICE_FORMAT_CUSTOM,
      formatter: axisRub,
      minMove: CHART_MIN_MOVE_ONE,
    },
  });
  cumSeries.setData(state.payload.ledger.map(r => ({ time: chartTime(r.date), value: r.cumulative_net_rub })));
  cumSeries.createPriceLine({
    price: CHART_DRAWDOWN_ZERO_PRICE,
    color: CHART_ZERO_LINE_COLOR,
    lineStyle: CHART_LINE_STYLE_SOLID,
    lineWidth: CHART_LINE_WIDTH_REFERENCE,
    axisLabelVisible: false,
  });

  let peak = -Infinity;
  state.drawdownByDate = {};
  const ddPoints = state.payload.ledger.map(r => {
    peak = Math.max(peak, r.cumulative_net_rub);
    const dd = r.cumulative_net_rub - peak;
    state.drawdownByDate[r.date] = dd;
    return { time: chartTime(r.date), value: dd };
  });
  const ddSeries = cumPane.addSeries(LWC.LineSeries, {
    color: COLORS.warn,
    lineWidth: CHART_LINE_WIDTH_REFERENCE,
    lineStyle: CHART_LINE_STYLE_DASHED,
    priceLineVisible: false,
    lastValueVisible: false,
    crosshairMarkerVisible: false,
    priceScaleId: 'left',
    priceFormat: {
      type: CHART_PRICE_FORMAT_CUSTOM,
      formatter: axisRub,
      minMove: CHART_MIN_MOVE_ONE,
    },
  });
  ddSeries.setData(ddPoints);

  return { nearSeries, farSeries, rawSpreadSeries, signalLevels, spreadSeries, volSeries, fundSeries, cumSeries, ddSeries };
}

export function markValidationStart(chart, stage, day) {
  if (!day) return () => {};
  const line = el('div', 'validation-line');
  const scale = chart.timeScale();
  line.hidden = true;
  line.setAttribute('aria-hidden', 'true');
  stage.append(line);
  const leftScaleWidth = () => {
    for (const p of chart.panes()) {
      if (!p.visible()) continue;
      try {
        return p.priceScale('left').width() || 0;
      } catch (_) {}
    }
    return 0;
  };
  const place = () => {
    if (!stage.isConnected) return;
    const x = scale.timeToCoordinate(chartTime(day));
    line.hidden = x == null || x < 0 || x >= scale.width();
    if (!line.hidden) {
      line.style.left = `${leftScaleWidth() + x}px`;
      line.style.bottom = `${scale.height()}px`;
    }
  };
  scale.subscribeVisibleLogicalRangeChange(place);
  scale.subscribeSizeChange(place);
  requestAnimationFrame(place);
  return () => requestAnimationFrame(place);
}

function markerColor(t, sel, fill = null) {
  if (sel) return '#ffffff';
  if (fill?.executed === false) return COLORS.warn;
  return t.net_rub > 0 ? COLORS.win : t.net_rub < 0 ? COLORS.loss : CHART_TRADE_FLAT_COLOR;
}
