/** Source prices are inspectable even when a financial calculation is unavailable. */
import { $, api, chartTime, el } from './dom.js';
import { chartOpts, makePane } from './chart-series.js';
import { state } from './state.js';

export async function showWindowContext(request, fresh) {
  const data = await api('/api/proof/context', { ...request, dataset_epoch: state.datasetEpoch });
  if (!fresh()) return;
  const charts = $('charts');
  $('charts-empty')?.remove();
  charts.append(el('p', 'status', data.notice));
  for (const leg of data.legs) {
    const points = leg.points.map(p => ({time: chartTime(p.time), value: p.value}));
    charts.append(el('p', '', `${leg.secid}: ${points.length} ценовых баров · ${leg.points[0]?.time || '—'} — ${leg.points.at(-1)?.time || '—'}`));
    if (!points.length) continue;
    const pane = makePane(charts, 'h-spread', leg.secid, 'Локальная цена · без финансового расчёта', '', false);
    const chart = LightweightCharts.createChart(pane, { ...chartOpts(), autoSize: true });
    chart.addSeries(LightweightCharts.LineSeries).setData(points);
    state.charts.push(chart);
    chart.timeScale().fitContent();
  }
  if (!data.legs.some(l => l.points.length)) charts.append(el('p', 'empty', 'Нет доступных локальных цен для графика.'));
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
