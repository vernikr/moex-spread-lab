import {
  COPY_FEEDBACK_MS,
  MS_PER_SECOND,
  PCT_MAX_FRACTION_DIGITS,
  PERCENT_BASE,
  PRICE_DECIMALS_COARSE,
  PRICE_DECIMALS_PRECISE,
  PRICE_DECIMALS_STANDARD,
  PRICE_TICKS_LARGE_ABS,
  PRICE_TICKS_SMALL_ABS,
  PROGRESS_INDETERMINATE_OPACITY,
  PROGRESS_PERCENT_MAX,
  PROGRESS_PERCENT_MIN,
  PROGRESS_TICK_FAST_MS,
  PROGRESS_TICK_IDLE_MS,
} from './constants.js';
export const $ = id => document.getElementById(id);

export const emit = (name, detail) => document.dispatchEvent(new CustomEvent(name, { detail }));

export const el = (tag, clsName, text) => {
  const n = document.createElement(tag);
  if (clsName) n.className = clsName;
  if (text != null) n.textContent = text;
  return n;
};

// Reuse locale formatters across ledger cells and chart labels. Constructing one
// for every number dominates rendering long intraday histories in Chromium.
const fixedFormatters = new Map();
function fixedFormatter(d) {
  if (!fixedFormatters.has(d)) {
    fixedFormatters.set(d, new Intl.NumberFormat('ru-RU', { minimumFractionDigits: d, maximumFractionDigits: d }));
  }
  return fixedFormatters.get(d);
}
const percentFormatter = new Intl.NumberFormat('ru-RU', { maximumFractionDigits: PCT_MAX_FRACTION_DIGITS });

export const fmt = (v, d = 0) => {
  if (v == null) return '—';
  const formatter = fixedFormatter(d);
  const formatted = formatter.format(Number(v));
  return formatted === `-${formatter.format(0)}` ? formatter.format(0) : formatted;
};

/* Negative zero is a display artefact, never a business value: a drawdown of
 * exactly zero must read "0,00", not "-0,00". Every formatter that renders a
 * signed amount normalises it away before handing the number to Intl. */
export const normalizeZero = v => (Number.isFinite(v) && v === 0 ? 0 : v);

export const rub = (v, d = 0) => (v == null ? '—' : `${v > 0 ? '+' : ''}${fmt(normalizeZero(v), d)} ₽`);
export const px = v =>
  v == null
    ? '—'
    : fmt(
        v,
        Math.abs(v) < PRICE_TICKS_SMALL_ABS
          ? PRICE_DECIMALS_PRECISE
          : Math.abs(v) < PRICE_TICKS_LARGE_ABS
            ? PRICE_DECIMALS_STANDARD
            : PRICE_DECIMALS_COARSE,
      );
export const cls = v => (v > 0 ? 'pos' : v < 0 ? 'neg' : '');
export const signed = v => (v == null ? '—' : `${v > 0 ? '+' : ''}${fmt(normalizeZero(v), 2)}`);

/* A magnitude rendered as a subtraction: the minus sign is written once, in
 * front of the absolute value. Values that are already negative (a drawdown,
 * a cash deficit) are shown with their own sign instead of a doubled one, and
 * an exact zero never becomes a negative zero. */
export const minus = (v, d = 0) => {
  if (v == null) return '—';
  const n = Number(v);
  if (!Number.isFinite(n)) return '—';
  const magnitude = fmt(Math.abs(n), d);
  return magnitude === fmt(0, d) ? magnitude : `−${magnitude}`;
};

export const pct = v => percentFormatter.format(Number(v)) + '%';
export const pp = v => (v == null ? 'нет оценки' : `${signed(v)} п.п./год`);
// Shared account_checks wording: the window table (tooltip) and the period
// result line describe the same cash-path diagnostics, so both use this text.
export const underwaterDiagnostics = (cash, rateFinite) => {
  if (!cash?.cash_shortfall_rows) return '';
  const parts = [
    `Дефицит свободных средств: ${cash.cash_shortfall_rows} сесс.; впервые ${cash.first_cash_shortfall_date}; минимум ${fmt(cash.minimum_free_cash_rub, 2)} ₽`,
  ];
  if (cash.max_virtual_topup_rub) parts.push(`макс. виртуальное покрытие ${fmt(cash.max_virtual_topup_rub, 2)} ₽`);
  if (cash.underwater_episodes) parts.push(`подводных эпизодов: ${cash.underwater_episodes} (до ${cash.max_underwater_sessions} сесс.)`);
  parts.push(
    rateFinite
      ? 'годовая оценка — TWR по дефицитному пути, не прямое отношение концов'
      : 'дефицит не запрещает годовую оценку (annual-excess.v2); её отсутствие объясняет отдельная причина',
  );
  return parts.join('; ') + '.';
};

export const FILL_RU = {
  next_open: 'следующее открытие',
  settlement: 'расчётная цена',
  same_day_settlement: 'расчёт в тот же день',
  next_close: 'следующее закрытие',
  reference_same_bar: 'справочное закрытие',
};

export const GROUP_RU = {
  stock: 'акции',
  index: 'индекс',
  interest: 'ставки',
  currency: 'валюта',
  commodity: 'сырьё',
};

const REASON_RU = {
  mean_reversion_exit: 'возврат к среднему',
  end_of_sample: 'конец выборки',
  end_of_window: 'конец окна',
  open_at_data_end_no_executable_exit: 'принудительная отметка в конце данных',
  perpetual_execution_window: 'окно исполнения перпетуала',
  basis_reached_trailing_median: 'базис достиг скользящей медианы',
  trailing_funding_non_positive: 'фондирование стало неположительным',
  expiry_buffer: 'буфер до экспирации',
  positive_trailing_funding: 'положительное фондирование',
  positive_trailing_funding_and_low_basis: 'фондирование положительно и базис низкий',
};

const COST_RU = {
  exchange_clearing: 'биржа и клиринг',
  broker: 'брокер',
  slippage: 'проскальзывание',
};

export const humanReason = r => (r ? REASON_RU[r] || String(r).replaceAll('_', ' ') : '');
export const humanCost = k => COST_RU[k] || String(k).replaceAll('_', ' ');

const HTML_ESCAPES = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
export const escapeHtml = v => String(v ?? '').replace(/[&<>"']/g, ch => HTML_ESCAPES[ch]);

export const COLORS = {
  near: '#6fb7ff',
  far: '#f3b36b',
  spread: '#70e1b9',
  vol: '#4d7fa6',
  volWin: '#2f8f6a',
  volLoss: '#a24d47',
  win: '#78e0b4',
  loss: '#f0928a',
  entry: '#d7e6f3',
  warn: '#e7bd82',
  fund: '#b39ddb',
};

export function status(text, ok = false) {
  const n = $('status');
  n.textContent = text;
  n.className = 'status' + (ok ? ' ok' : '');
}

const PROGRESS_PRIORITY = ['search', 'chart', 'plateau', 'windows', 'boot'];
const progressChannels = new Map();
let progressTicker = null;
let progressHideTimer = null;

function renderProgressUi() {
  const ch = PROGRESS_PRIORITY.map(k => progressChannels.get(k)).find(Boolean);
  const barWrap = $('render-progress');
  const bar = $('render-progress-bar');
  const pill = $('progress-pill');
  if (!ch) {
    clearInterval(progressTicker);
    progressTicker = null;
    if (!progressHideTimer) {
      barWrap.classList.remove('active');
      barWrap.setAttribute('aria-hidden', 'true');
      bar.style.width = '0%';
      barWrap.setAttribute('aria-valuenow', '0');
      barWrap.setAttribute('aria-valuetext', 'Ожидание');
      pill.hidden = true;
      pill.textContent = '';
    }
    return;
  }
  clearTimeout(progressHideTimer);
  progressHideTimer = null;
  if (ch.ceiling > ch.floor && ch.tauMs) {
    const ease = 1 - Math.exp(-Math.max(0, performance.now() - ch.startedAt) / ch.tauMs);
    ch.visual = Math.min(ch.ceiling, Math.max(ch.visual, ch.floor + (ch.ceiling - ch.floor) * ease));
  } else {
    ch.visual = ch.floor;
  }
  const pctVal = Math.max(PROGRESS_PERCENT_MIN, Math.min(PROGRESS_PERCENT_MAX, Math.round(ch.visual)));
  const elapsed = Math.floor((performance.now() - ch.startedAt) / MS_PER_SECOND);
  const text = ch.indeterminate
    ? `${ch.label}${elapsed ? ` · ${elapsed} с` : ''}`
    : ch.label ? `${ch.label} · ${pctVal}%` : `${pctVal}%`;
  barWrap.classList.add('active');
  barWrap.setAttribute('aria-hidden', 'false');
  if (ch.indeterminate) barWrap.removeAttribute('aria-valuenow');
  else barWrap.setAttribute('aria-valuenow', String(pctVal));
  barWrap.setAttribute('aria-valuetext', text);
  bar.style.width = ch.indeterminate ? PERCENT_BASE + '%' : pctVal + '%';
  bar.style.opacity = ch.indeterminate ? String(PROGRESS_INDETERMINATE_OPACITY) : '1';
  pill.hidden = false;
  pill.textContent = text;
}

export function startProgress(channel, label, floor = 2, ceiling = floor, tauMs = 0) {
  const ceil = Math.max(floor, ceiling);
  progressChannels.set(channel, { label, floor, ceiling: ceil, tauMs, startedAt: performance.now(), visual: floor });
  if (ceil > floor && tauMs > 0 && !progressTicker) progressTicker = setInterval(renderProgressUi, PROGRESS_TICK_FAST_MS);
  renderProgressUi();
}

export function startWaiting(channel, label) {
  const previous = progressChannels.get(channel);
  progressChannels.set(channel, {
    label, floor: 0, ceiling: 0, visual: 0, indeterminate: true,
    startedAt: previous?.indeterminate ? previous.startedAt : performance.now(),
  });
  if (!progressTicker) progressTicker = setInterval(renderProgressUi, PROGRESS_TICK_IDLE_MS);
  renderProgressUi();
}

export function updateProgressChannel(channel, pctVal, label = '', ceiling = null, tauMs = 0) {
  const prev = progressChannels.get(channel);
  const floor = prev ? Math.max(prev.floor, prev.visual, pctVal) : pctVal;
  startProgress(channel, label || prev?.label || '', floor, ceiling ?? floor, tauMs);
}

export function finishProgress(channel) {
  if (!progressChannels.delete(channel)) return;
  if (progressChannels.size) {
    renderProgressUi();
    return;
  }
  const barWrap = $('render-progress');
  barWrap.classList.add('active');
  barWrap.setAttribute('aria-valuenow', String(PROGRESS_PERCENT_MAX));
  $('render-progress-bar').style.width = PERCENT_BASE + '%';
  clearTimeout(progressHideTimer);
  progressHideTimer = setTimeout(() => {
    progressHideTimer = null;
    renderProgressUi();
  }, COPY_FEEDBACK_MS);
}

export function chartTime(value) {
  if (typeof value !== 'string' || !value.includes('T')) return value;
  const ms = Date.parse(/(?:Z|[+-]\d\d:\d\d)$/i.test(value) ? value : value + '+03:00');
  return Number.isFinite(ms) ? Math.floor(ms / MS_PER_SECOND) : value;
}

const MOSCOW_DATE = { timeZone: 'Europe/Moscow', year: 'numeric', month: '2-digit', day: '2-digit' };
const moscowDateFormatter = new Intl.DateTimeFormat('ru-RU', MOSCOW_DATE);
const moscowDateTimeFormatter = new Intl.DateTimeFormat('ru-RU', { ...MOSCOW_DATE, hour: '2-digit', minute: '2-digit' });

export function displayTime(value) {
  const stamp = chartTime(value);
  return typeof stamp === 'number' ? moscowDateTimeFormatter.format(new Date(stamp * MS_PER_SECOND)) : value;
}

export function axisDateParts(time) {
  if (typeof time === 'number') {
    const [day, month, year] = moscowDateFormatter.format(new Date(time * MS_PER_SECOND)).split('.');
    return { day, month, year };
  }
  if (typeof time === 'string') {
    const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(time);
    return m ? { year: m[1], month: m[2], day: m[3] } : null;
  }
  return time?.year
    ? { year: String(time.year), month: String(time.month).padStart(2, '0'), day: String(time.day).padStart(2, '0') }
    : null;
}

export function axisDateText(time) {
  const p = axisDateParts(time);
  return p ? `${p.day}.${p.month}.${p.year}` : null;
}

export function bindBackdropClose(dlg, onClose, guard = () => false) {
  dlg.addEventListener('click', e => {
    if (guard() || e.target !== dlg) return;
    const r = dlg.getBoundingClientRect();
    if (e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom) onClose();
  });
}

async function readJson(r) {
  const d = await r.json();
  if (!r.ok) {
    if (r.status === 409 && d.error === 'dataset_epoch mismatch') {
      emit('moex:stale-epoch');
      throw Error('Данные обновились. Обновляем каталог…');
    }
    throw Error(d.error || `Request failed (${r.status})`);
  }
  return d;
}

export function api(path, body, signal) {
  // The signal must reach GETs too: a superseded catalog read otherwise lands after a newer one.
  const init = body ? { signal, method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : { signal };
  return window.fetch(path, init).then(readJson);
}

export async function apiStream(path, body, signal, onProgress, onPrimary) {
  const r = await window.fetch(path, {
    signal,
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-Progress-Stream': '1' },
    body: JSON.stringify(body),
  });
  if (!r.ok || !(r.headers.get('Content-Type') || '').toLowerCase().includes('ndjson') || !r.body) {
    return readJson(r);
  }
  const reader = r.body.getReader();
  const dec = new TextDecoder();
  let buf = '';
  let result = null;
  for (;;) {
    const { value, done } = await reader.read();
    if (value || done) buf += dec.decode(value, { stream: !done });
    const lines = (done ? buf + '\n' : buf).split('\n');
    buf = lines.pop();
    for (const raw of lines) {
      const line = raw.trim();
      if (!line) continue;
      const msg = JSON.parse(line);
      if (msg.type === 'progress') onProgress?.(msg);
      else if (msg.type === 'primary') onPrimary?.(msg.data);
      else if (msg.type === 'error') throw Error(msg.error || 'Request failed');
      else if (msg.type === 'result') result = msg.data;
    }
    if (done) break;
  }
  if (result == null) throw Error('Пустой ответ сервера');
  return result;
}
