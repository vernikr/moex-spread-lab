import {
  CHART_BASELINE_TYPE_PRICE,
  CHART_CASH_SHORTFALL_TOLERANCE_RUB,
  CHART_FREE_ABOVE_FILL_1,
  CHART_FREE_ABOVE_FILL_2,
  CHART_FREE_ABOVE_LINE_COLOR,
  CHART_FREE_BELOW_FILL_1,
  CHART_FREE_BELOW_FILL_2,
  CHART_FREE_BELOW_LINE_COLOR,
  CHART_FREE_CASH_BASE_LEVEL,
  CHART_LINE_STYLE_SOLID,
  CHART_LINE_WIDTH_REFERENCE,
  CHART_MIN_MOVE_ONE,
  CHART_MS_PER_DAY,
  CHART_PRICE_FORMAT_CUSTOM,
  CHART_ZERO_LINE_COLOR,
} from './constants.js';
import { chartTime } from './dom.js';
import { state } from './state.js';

/** Free-capital pane: the baseline series over replayed free cash and its underwater episode index. */

const axisRub = v => (Number.isFinite(v) ? Math.round(v) + ' ₽' : '—');

/* Underwater episode index: contiguous runs of negative free cash, one O(N) pass per rendered ledger. */

export function indexUnderwaterEpisodes() {
  state.underwaterByDate = {};
  const ledger = state.payload?.ledger?.filter(r => r.free_cash_rub != null) || [];
  let current = null;
  const closeEpisode = recovery => {
    if (!current) return;
    current.end = current.dates[current.dates.length - 1];
    current.recovery = recovery ? recovery.date : null;
    current.ongoing = !recovery && current.end === ledger[ledger.length - 1]?.date;
    const spanMs = Date.parse(current.end) - Date.parse(current.start);
    current.spanDays = Number.isFinite(spanMs) ? Math.round(spanMs / CHART_MS_PER_DAY) : null;
    current = null;
  };
  for (const r of ledger) {
    const underwater = r.cash_shortfall === true || r.free_cash_rub < -CHART_CASH_SHORTFALL_TOLERANCE_RUB;
    if (!underwater) {
      closeEpisode(r);
      continue;
    }
    if (!current) current = { start: r.date, dates: [], minFreeRub: r.free_cash_rub, minFreeDate: r.date };
    current.dates.push(r.date);
    if (r.free_cash_rub < current.minFreeRub) {
      current.minFreeRub = r.free_cash_rub;
      current.minFreeDate = r.date;
    }
    state.underwaterByDate[r.date] = current;
  }
  closeEpisode(null);
}

/* Free capital: positive above the zero baseline, red deficit below. Rows
 * without the field (third-party plugin payloads) keep the pane empty. */
export function buildFreeSeries({ LWC, cFree }) {
  if (!cFree) return null;
  const series = cFree.addSeries(LWC.BaselineSeries, {
    baseValue: { type: CHART_BASELINE_TYPE_PRICE, price: CHART_FREE_CASH_BASE_LEVEL },
    topLineColor: CHART_FREE_ABOVE_LINE_COLOR,
    topFillColor1: CHART_FREE_ABOVE_FILL_1,
    topFillColor2: CHART_FREE_ABOVE_FILL_2,
    bottomLineColor: CHART_FREE_BELOW_LINE_COLOR,
    bottomFillColor1: CHART_FREE_BELOW_FILL_1,
    bottomFillColor2: CHART_FREE_BELOW_FILL_2,
    priceLineVisible: false,
    lastValueVisible: false,
    priceFormat: {
      type: CHART_PRICE_FORMAT_CUSTOM,
      formatter: axisRub,
      minMove: CHART_MIN_MOVE_ONE,
    },
  });
  series.setData(
    state.payload.ledger
      .filter(r => r.free_cash_rub != null)
      .map(r => ({ time: chartTime(r.date), value: r.free_cash_rub })),
  );
  series.createPriceLine({
    price: CHART_FREE_CASH_BASE_LEVEL,
    color: CHART_ZERO_LINE_COLOR,
    lineStyle: CHART_LINE_STYLE_SOLID,
    lineWidth: CHART_LINE_WIDTH_REFERENCE,
    axisLabelVisible: false,
    title: '',
  });
  return series;
}
