/** Source prices are inspectable even when a financial calculation is unavailable. */
import { CHART_LINE_WIDTH_MAIN } from './constants.js';
import { $, el } from './dom.js';
import { COLORS, chartTime } from './format.js';
import { api } from './http.js';
import { attachPaneChrome, chartOpts } from './chart-series.js';
import { state } from './state.js';

export async function showWindowContext(request, fresh) {
  const data = await api('/api/proof/context', { ...request, dataset_epoch: state.datasetEpoch });
  if (!fresh()) return;
  const charts = $('charts');
  $('charts-empty')?.remove();
  charts.append(el('p', 'status', data.notice));
  const nonEmptyLegs = data.legs.filter(leg => leg.points.length > 0);
  for (const leg of data.legs) {
    charts.append(
      el('p', '', `${leg.secid}: ${leg.points.length} ценовых баров · ${leg.points[0]?.time || '—'} — ${leg.points.at(-1)?.time || '—'}`),
    );
  }
  if (nonEmptyLegs.length) {
    const stage = el('div', 'chart-stage context-stage');
    charts.append(stage);
    const LWC = window.LightweightCharts;
    const chart = LWC.createChart(stage, chartOpts());
    const colors = [COLORS.near, COLORS.far, COLORS.spread];
    const specs = nonEmptyLegs.map((leg, idx) => {
      const pane = idx === 0 ? chart.panes()[0] : chart.addPane(true);
      pane.setPreserveEmptyPane(true);
      const series = pane.addSeries(LightweightCharts.LineSeries, {
        color: colors[idx % colors.length],
        lineWidth: CHART_LINE_WIDTH_MAIN,
        priceLineVisible: false,
        lastValueVisible: false,
      });
      series.setData(leg.points.map(p => ({ time: chartTime(p.time), value: p.value })));
      return {
        pane,
        key: `ctx-${idx}`,
        title: leg.secid,
        tagline: 'Локальная цена · без финансового расчёта',
        legend: [],
      };
    });
    const mountChrome = () => specs.forEach(s => attachPaneChrome(s.pane, s));
    mountChrome();
    requestAnimationFrame(mountChrome);
    state.chart = chart;
    state.markers = null;
    chart.timeScale().fitContent();
  } else {
    charts.append(el('p', 'empty', 'Нет доступных локальных цен для графика.'));
  }
  for (const error of data.errors) charts.append(el('p', 'status', error));
  const details = el('details');
  details.append(el('summary', '', 'Доступные сведения и ограничения окна'));
  details.append(el('pre', '', JSON.stringify(data.metadata, null, 2)));
  charts.append(details);
  // Replace the "loading prices" placeholder instead of stacking the notice above it.
  const notes = $('notes');
  $('ledger-table').replaceChildren(el('p', '', data.notice), ...(notes ? [notes] : []));
  $('chart-scope').textContent = 'Просмотр цен · без финансового расчёта';
}
