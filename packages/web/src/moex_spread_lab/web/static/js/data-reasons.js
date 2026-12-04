import { FX_SWAP_SUPPORTED_FROM } from './constants.js';
import { el } from './dom.js';

export const REASON_DICTIONARY = {
  historical_fx_swap_unsupported: {
    short: 'исторический период не поддерживается',
    heading: () => 'Нет подтверждённых исторических своп-пунктов',
    body: () => `Для валютных вечных фьючерсов временно поддерживается расчёт с ${FX_SWAP_SUPPORTED_FROM}. Выберите более поздний период; повторная загрузка не снимает это ограничение.`,
  },
  no_local_file: {
    short: 'нужна загрузка данных',
    heading: diag => `Нет локальных данных для ${diag?.secid || 'инструмента'}`,
    body: () => 'Локальный кэш свечей для выбранного интервала отсутствует.',
  },
  h1_outside_known_paths: {
    short: 'нет часовых данных',
    heading: diag => `Нет часовых данных для ${diag?.secid || 'инструмента'}`,
    body: diag =>
      diag?.cached_from && diag?.cached_till
        ? `Доступна дневная история: ${diag.cached_from} — ${diag.cached_till}.`
        : diag?.cached_till
          ? `Доступна дневная история до ${diag.cached_till}.`
          : 'Локальные часовые свечи не загружены.',
  },
  contract_terms_missing: {
    short: 'неполная спецификация',
    heading: diag => `Нет полной спецификации ${diag?.secid || 'контракта'}`,
    body: () => 'Свечи не заменяют параметры лота, шага цены и ГО. Обновите общий набор данных. Если источник не предоставляет спецификацию, расчёт недоступен.',
  },
  candle_history_unverified: {
    short: 'дневные свечи не сверены с итогами',
    heading: () => 'Нужна сверка дневной истории',
    body: () => 'Свечи и опубликованные итоги не удалось согласовать. Обновите данные; прежний набор остаётся активным.',
  },
  candle_retrieval_gap: {
    short: 'обнаружена потеря дневной свечи',
    heading: () => 'Контрольный запрос нашёл пропущенную свечу',
    body: () => 'Повторите загрузку полного диапазона. Неполный набор не применён.',
  },
  candle_source_inconsistent: {
    short: 'источник возвращает противоречивые данные',
    heading: () => 'Сделки есть, но источник не возвращает свечу',
    body: () => 'Контрольный запрос подтвердил отсутствие дневной свечи при наличии сделок в итогах. Новый набор не применён; свеча не синтезируется.',
  },
  candle_retrieval_unverified: {
    short: 'полнота получения свечей не подтверждена',
    heading: () => 'Нужна проверка получения свечей',
    body: () => 'Наличие крайних свечей не подтверждает весь диапазон. Повторите загрузку для проверки источника; прежний набор сохранён.',
  },
  invalid_data: {
    short: 'требуется обновление кэша',
    heading: diag => `Локальные данные для ${diag?.secid || 'инструмента'} устарели`,
    body: () => 'Контрольная сумма локального кэша не совпадает с текущей спецификацией.',
  },
  intraday_not_supported: {
    short: 'интервал не поддерживается',
    heading: diag => `Интервал не поддерживается для ${diag?.secid || 'инструмента'}`,
    body: () => 'Выбранная стратегия требует дневных расчётных данных.',
  },
  few_observations: {
    short: 'недостаточно наблюдений',
    heading: diag => `Недостаточно общих наблюдений для ${diag?.secid || 'инструмента'}`,
    body: () => 'Для расчёта требуется минимум два общих ценовых наблюдения.',
  },
  unknown: {
    short: 'данные недоступны',
    heading: diag => `Данные недоступны для ${diag?.secid || 'инструмента'}`,
    body: () => 'Локальные данные для выбранного инструмента недоступны.',
  },
};

export function diagnosticCode(pair) {
  const code = pair?.data_diagnostics?.code;
  if (code && Object.hasOwn(REASON_DICTIONARY, code)) return code;
  return 'unknown';
}

export function sanitizeReasonText(text) {
  if (!text || /\.json\b/i.test(text)) return '';
  return text;
}

export function shortReason(pair, slot) {
  const code = diagnosticCode(pair);
  if (code !== 'unknown') return REASON_DICTIONARY[code].short;
  const clean = sanitizeReasonText(pair?.data_reasons?.[slot]);
  return clean || REASON_DICTIONARY.unknown.short;
}

export function buildShortfallBanner(pair, { onSwitchToDaily, onHowToLoad } = {}) {
  const diag = pair?.data_diagnostics || {
    code: diagnosticCode(pair),
    secid: pair?.near || pair?.id || 'инструмента',
    timeframe: pair?.timeframe || '1d',
  };
  const entry = REASON_DICTIONARY[diagnosticCode(pair)] || REASON_DICTIONARY.unknown;
  const box = el('div', 'shortfall-banner');
  box.setAttribute('role', 'status');
  box.dataset.reasonCode = diagnosticCode(pair);

  const title = el('div', 'shortfall-title', entry.heading(diag));
  const body = el('p', 'shortfall-body', entry.body(diag));
  const actions = el('div', 'shortfall-actions');

  const canSwitchDaily =
    diag.timeframe && diag.timeframe !== '1d' && (diag.cached_till || diag.cached_from || diag.action === 'switch_to_1d');
  if (canSwitchDaily && onSwitchToDaily) {
    const btnDaily = Object.assign(el('button', 'ghost apply', 'Показать на дневном интервале'), { type: 'button' });
    btnDaily.dataset.action = 'switch-1d';
    btnDaily.addEventListener('click', () => onSwitchToDaily());
    actions.append(btnDaily);
  }
  if (onHowToLoad && diag.code !== 'historical_fx_swap_unsupported') {
    const btnLoad = Object.assign(el('button', 'ghost', 'Как загрузить'), { type: 'button' });
    btnLoad.dataset.action = 'how-to-load';
    btnLoad.addEventListener('click', () => onHowToLoad(diag));
    actions.append(btnLoad);
  }
  box.append(title, body);
  if (actions.childElementCount) box.append(actions);
  return box;
}

export function intakeCommandFor(diag) {
  const tf = diag?.timeframe || '1h';
  if (tf === '1h') return 'uv run moex-spread-lab fetch-h1-candles';
  return 'uv run moex-spread-lab fetch-iss-catalog';
}
