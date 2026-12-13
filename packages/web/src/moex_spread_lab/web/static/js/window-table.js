import {
  FX_SWAP_SUPPORTED_FROM,
  ISO_DATE_LEN,
  ISO_MONTH_LEN,
  WINDOW_RATE_SIGNIFICANT_DIGITS,
  CALENDAR_MONTHS_PER_YEAR,
  PROGRESS_WINDOWS_CEIL_PCT,
  PROGRESS_WINDOWS_FLOOR_PCT,
  PROGRESS_WINDOWS_TAU_MS,
  WINDOW_READINGS_DELAY_MS,
} from './constants.js';
import { $, el } from './dom.js';
import { FILL_RU, cls, fmt, signed, underwaterDiagnostics } from './format.js';
import { apiStream } from './http.js';
import { finishProgress, startProgress, updateProgressChannel } from './progress.js';
import { EVENTS, emit } from './events.js';
import { generations } from './generation.js';
import { diagnosticCode, shortReason } from './data-reasons.js';
import { state, strategyLabel, targetKey } from './state.js';
import { executionSettingsKey } from './settings-identity.js';
import { proofPlanKey } from './strategy-plans.js';

import { rememberWindow, windowPlan, windowSnapshot } from './window-memory.js';

export const windowHeading = () => (state.universe === 'pair_screen' ? 'Исторические окна' : 'Календарные окна');

export const recentWindows = b =>
  [...b.children].sort(
    (a, x) => String(x.to || '').localeCompare(String(a.to || '')) || String(x.from || '').localeCompare(String(a.from || '')) || a.key.localeCompare(x.key),
  );

const rateFormat = new Intl.NumberFormat('ru-RU', { maximumSignificantDigits: WINDOW_RATE_SIGNIFICANT_DIGITS, useGrouping: false, signDisplay: 'exceptZero' });
export function windowMonths(from, to) {
  // Hourly windows carry a timestamp: only the day part is a date.
  if (!from || !to) return '—';
  const start = new Date(from.slice(0, ISO_DATE_LEN) + 'T00:00:00Z');
  const end = new Date(to.slice(0, ISO_DATE_LEN) + 'T00:00:00Z');
  const days = new Date(Date.UTC(start.getUTCFullYear(), start.getUTCMonth() + 1, 0)).getUTCDate();
  return String(Math.round((end.getUTCFullYear() - start.getUTCFullYear()) * CALENDAR_MONTHS_PER_YEAR + end.getUTCMonth() - start.getUTCMonth() + (end.getUTCDate() - start.getUTCDate()) / days));
}
/* Review gen.1: a window is labelled by its month as "mm.yyyy" (03.2026), so the
 * list reads as a calendar rather than as ISO year prefixes. */
const periodMonth = d => {
  if (!d) return '';
  const token = d.slice(0, ISO_MONTH_LEN);
  const [year, month] = token.split('-');
  return month && year ? `${month}.${year}` : '';
};

function windowRow(l, onOpen, onCheck) {
  const row = el('tr', 'picker-row window-row' + (!l.enabled ? ' unavailable' : ''));
  row.dataset.leaf = l.key;
  row.dataset.from = l.from || '';
  row.dataset.to = l.to || '';
  const cb = Object.assign(document.createElement('input'), { type: 'checkbox', className: 'pick-check', _leaves: () => [l] });
  cb.setAttribute('aria-label', 'Включить в подбор: ' + l.period);
  cb.addEventListener('change', () => onCheck([l], cb.checked));
  const check = el('td');
  if (l.enabled) check.append(cb);
  const cell = el('td', 'window-period');
  const button = el('button', 'pick-name', l.from ? periodMonth(l.from) : 'Нет истории');
  button.type = 'button';
  button.title = (l.observations ? `${l.period} · ${l.observations} расчётных наблюдений` : l.period) + (l.meta?.price_source_label ? ` · ${l.meta.price_source_label}` : '');
  const prices = l.meta?.price_coverage;
  if (prices) button.title += ` · Ценовая история: ${prices.from || '—'} — ${prices.to || '—'}, ${prices.observations} баров`;
  if (l.meta?.history_support?.supported_from && prices?.from < l.meta.history_support.supported_from) {
    button.title += ` · Финансовый расчёт только с ${l.meta.history_support.supported_from}: до этой даты нет подтверждённого фондирования`;
  }
  const unsupported = diagnosticCode(l.meta) === 'historical_fx_swap_unsupported';
  if (unsupported) {
    button.title += ` · Расчёт до ${FX_SWAP_SUPPORTED_FROM.split('-').reverse().join('.')} не поддерживается: нет подтверждённых данных фондирования`;
    row.title = button.title;
  }
  // The selected row is already open: its date only shows the tooltip, no reload.
  button.addEventListener('click', () => {
    if (!row.classList.contains('current')) onOpen(l.key);
  });
  cell.append(button);
  if (!l.enabled && !unsupported) {
    const missing = el('span', 'window-download', '⇩');
    missing.dataset.icon = 'download';
    missing.title = `Нужна загрузка: ${shortReason(l.meta, 'mean_reversion')}`;
    missing.setAttribute('role', 'img');
    missing.setAttribute('aria-label', missing.title);
    cell.append(missing);
  }
  const ticker = el('td', 'window-ticker', l.meta?.far || l.target.pair?.split('/').at(-1) || '—');
  const months = el('td', 'window-number', windowMonths(l.from, l.to));
  months.dataset.metric = 'months';
  months.title = l.period;
  row.append(check, ticker, cell, months);
  for (const name of ['trades', 'rate']) {
    const td = el('td', 'window-number', '—');
    td.dataset.metric = name;
    row.append(td);
  }
  {
    row.addEventListener('click', e => {
      if (!e.target.closest('button,input')) onOpen(l.key);
    });
  }
  return row;
}

export function renderWindowTable(b, onOpen, onCheck) {
  const table = el('table', 'window-table');
  table.setAttribute('aria-label', 'Исторические окна и текущая симуляция');
  const head = el('thead');
  const tr = el('tr');
  for (const [label, title] of [
    ['', 'Отметить для совместного подбора'],
    ['Тикер', 'Тикер дальней ноги'],
    ['Начало', 'Начальный месяц локальной истории; точные даты в подсказке'],
    ['Мес.', 'Календарная продолжительность окна в месяцах, округлённая до целого'],
    ['Сд.', 'Число принятых входов во всей текущей симуляции; открытые позиции учитываются'],
    ['п.п./г', 'Годовая доходность сверх LQDT в процентных пунктах: проверка, если включена, иначе обучение'],
  ]) {
    tr.append(Object.assign(el('th', '', label), { scope: 'col', title }));
  }
  head.append(tr);
  const body = el('tbody');
  for (const l of recentWindows(b)) body.append(windowRow(l, onOpen, onCheck));
  table.append(head, body);
  $('window-list').replaceChildren(table);
}

export function cacheWindowProof(req, p, common = false) {
  rememberWindow(req, {
    status: 'measured',
    selection: p.selection,
    run_id: p.run_id,
    trades: p.summary.trades,
    closed_trades: p.summary.closed_trades,
    open_positions: p.summary.open_positions,
    annualized_excess_pp: p.evaluation.result.annualized_excess_pp,
    evaluation: p.evaluation,
    window: p.window,
    execution_reference: p.execution_reference,
    liquid_window: p.provenance?.liquid_window,
  }, common);
  paintWindowReadings();
}

export function paintWindowReadings() {
  for (const row of $('window-list').querySelectorAll('tr[data-leaf]')) {
    const l = state.leaves.get(row.dataset.leaf);
    if (!l) continue;
    const saved = windowSnapshot(l);
    const plan = saved || windowPlan(l);
    const reading = saved?.reading;
    const count = row.querySelector('[data-metric=trades]');
    const rate = row.querySelector('[data-metric=rate]');
    const months = row.querySelector('[data-metric=months]');
    row.dataset.reading = reading?.status || (!l.enabled ? 'missing' : 'pending');
    count.textContent = reading?.trades == null ? '—' : String(reading.trades);
    rate.textContent = reading?.annualized_excess_pp == null ? '—' : rateFormat.format(reading.annualized_excess_pp);
    // Colour follows the sign; a same-bar reference result carries the 'ref' class and its tooltip.
    rate.className = 'window-number ' + cls(reading?.annualized_excess_pp) + (reading?.execution_reference ? ' ref' : '');
    // Pair windows under a liquid sub-period show "liquid of total" months (calendar ignores the setting).
    const liquidShown = state.universe === 'pair_screen' && state.preferences.liquidity_period !== 'full';
    const liquid = reading?.liquid_window;
    const total = windowMonths(l.from, l.to);
    months.textContent =
      liquidShown && total !== '—' ? `${liquid ? windowMonths(liquid.first_session, liquid.last_session) : '—'} из ${total}` : total;
    months.title = liquid ? `${l.period} · ликвидный подпериод ${liquid.first_session} — ${liquid.last_session}` : l.period;
    const e = reading?.evaluation;
    const period = e?.periods?.[e.result_basis];
    const reason = reading?.reason || e?.result?.reason || (!l.enabled ? 'Нужна загрузка локальных данных.' : 'Выполняется расчёт для этих параметров.');
    const cash = e?.account_checks;
    const cashNote = underwaterDiagnostics(cash, reading?.annualized_excess_pp != null);
    const settings = `${strategyLabel(plan.req.strategy)} · ${FILL_RU[plan.req.fill] || plan.req.fill || 'справочное закрытие'} · ${JSON.stringify(plan.req.parameters)} · ${plan.common ? 'общие параметры' : 'параметры окна'} · капитал ${fmt(e?.initial_capital_rub ?? state.preferences.initial_capital_rub, 2)} ₽`;
    count.title = reading?.trades == null ? reason : `Вся симуляция: ${reading.trades} входов; ${reading.closed_trades} закрыто, ${reading.open_positions} открыто на конце. ${settings}`;
    rate.title = [
      reading?.status === 'measured' && reading.annualized_excess_pp == null ? 'Годовая оценка недоступна.' : '',
      cashNote,
      reading?.execution_reference ? 'Справочный same-bar результат, не исполнимая доходность.' : '',
      reading?.annualized_excess_pp == null ? reason : `${signed(reading.annualized_excess_pp)} п.п./год сверх LQDT · ${e?.result_basis === 'validation' ? 'проверка' : 'обучение'}: ${period ? period.join(' — ') : '—'}.`,
      e?.result?.reason || '',
      settings,
    ]
      .filter((text, i, items) => text && items.indexOf(text) === i)
      .join(' ');
    rate.tabIndex = 0;
    rate.setAttribute('aria-label', rate.title);
    row.dataset.rateState =
      reading?.annualized_excess_pp != null
        ? 'measured'
        : reading?.status === 'measured'
          ? 'unavailable'
          : reading?.status || (!l.enabled ? 'missing' : 'pending');
    row.dataset.runId = reading?.run_id || '';
    row.dataset.reference = String(!!reading?.execution_reference);
  }
}

export function stopWindowReadings() {
  const version = generations.windows.next();
  clearTimeout(state.windowReadTimer);
  state.windowReadTimer = null;
  state.windowReadController?.abort();
  state.windowReadController = null;
  finishProgress('windows');
  const wl = $('window-label');
  if (wl) wl.textContent = windowHeading();
  return version;
}

export function refreshWindowReadings(delay = WINDOW_READINGS_DELAY_MS) {
  const version = stopWindowReadings();
  paintWindowReadings();
  const branch = state.branchId;
  state.windowReadTimer = setTimeout(async () => {
    const pending = (state.branches.get(branch)?.children || [])
      .filter(l => l.enabled)
      .filter(l => l.key !== state.leafId)
      .map(l => ({ leaf: l, previous: state.windowSnapshots.get(l.key), ...windowPlan(l) }))
      .filter(p => !state.windowReadings.has(proofPlanKey(p.req)));
    if (!pending.length) return;
    const controller = new AbortController();
    state.windowReadController = controller;
    const wanted = new Map(pending.map(p => [p.leaf.key, p]));
    const baseLabel = windowHeading();
    startProgress(
      'windows',
      `Окна: 0/${pending.length}`,
      PROGRESS_WINDOWS_FLOOR_PCT,
      PROGRESS_WINDOWS_CEIL_PCT,
      PROGRESS_WINDOWS_TAU_MS,
    );
    $('window-label').textContent = `${baseLabel} · 0/${pending.length}`;
    try {
      const r = await apiStream('/api/proof/windows', { requests: pending.map(p => p.req), dataset_epoch: state.datasetEpoch }, controller.signal, ev => {
        if (!generations.windows.isCurrent(version) || branch !== state.branchId) return;
        const pctVal = Math.round(ev.percent || 0);
        updateProgressChannel('windows', ev.percent || 0, ev.label || `Окна: ${ev.done}/${ev.total}`);
        $('window-label').textContent = `${baseLabel} · ${ev.done}/${ev.total} (${pctVal}%)`;
      });
      if (!generations.windows.isCurrent(version) || branch !== state.branchId) return;
      if (executionSettingsKey(r) !== executionSettingsKey(state.preferences)) {
        emit(EVENTS.STALE_SETTINGS);
        return;
      }
      for (const reading of r.rows) {
        const p = wanted.get(targetKey(reading.target));
        if (p && state.windowSnapshots.get(p.leaf.key) === p.previous) rememberWindow(p.req, reading, p.common);
      }
      paintWindowReadings();
    } catch (e) {
      if (generations.windows.isCurrent(version)) {
        for (const p of pending) {
          if (state.windowSnapshots.get(p.leaf.key) === p.previous) rememberWindow(p.req, { status: 'unavailable', reason: e.message }, p.common);
        }
        paintWindowReadings();
      }
    } finally {
      if (generations.windows.isCurrent(version)) {
        state.windowReadController = null;
        finishProgress('windows');
        $('window-label').textContent = windowHeading();
      }
    }
  }, delay);
}
