import {
  MS_PER_SECOND,
  PCT_MAX_FRACTION_DIGITS,
  PRICE_DECIMALS_COARSE,
  PRICE_DECIMALS_PRECISE,
  PRICE_DECIMALS_STANDARD,
  PRICE_TICKS_LARGE_ABS,
  PRICE_TICKS_SMALL_ABS,
} from './constants.js';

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
  const parts = axisDateParts(time);
  return parts ? `${parts.day}.${parts.month}.${parts.year}` : null;
}
