import { FX_SWAP_SUPPORTED_FROM } from './constants.js';
import { $, el } from './dom.js';
import { api, apiStream } from './http.js';
import { generations } from './generation.js';

let controller = null;
let refreshBlocked = true;
const REASONS = {
  candle_history_calendar_difference: 'Календарные даты свечей и дневных итогов различаются. Оба источника проверены отдельно; дата клиринга и нулевая ставка из этого не выводятся.',
  candle_history_unverified: 'Дневные свечи не удалось сверить с опубликованными итогами. Прежний набор сохранён.',
  candle_retrieval_gap: 'Контрольный запрос обнаружил потерянную дневную свечу. Повторите загрузку полного диапазона.',
  candle_source_inconsistent: 'Источник сообщает о сделках, но не возвращает дневную свечу даже в контрольном запросе. Данные не применены.',
  historical_fx_swap_unsupported: `Временно поддерживается расчёт с ${FX_SWAP_SUPPORTED_FROM}: ранние своп-пункты не подтверждены. Ценовая история сохраняется.`,
  tls_error: 'Не удалось проверить сертификат MOEX. Проверьте системное хранилище доверенных сертификатов; проверка TLS не отключается.',
  retryable: 'MOEX временно недоступна или ограничила частоту запросов. Автоматические повторы исчерпаны. Можно повторить загрузку недостающих данных позже.',
  source_refused: 'MOEX отказала в доступе к данным.',
  not_exists: 'Источник не предоставляет необходимую историю.',
  empty_response: 'MOEX вернула пустой ответ. Наличие истории не подтверждено.',
  contract_terms_missing: 'Недостаточно параметров контракта: нужны лот, единица котировки и шаг цены (точный либо из текущего контракта того же семейства и размера). ГО обязательно рассчитывается выбранным методом в настройках; биржевое ГО его не заменяет.',
  current_contract_tick_fallback: 'Исторический шаг цены не подтверждён: использован шаг текущего контракта того же семейства и размера. Контракт-источник',
  invalid_data: 'Полученные данные не прошли проверку.',
  candle_retrieval_unverified: 'Полнота получения свечей не подтверждена. Повторите загрузку; прежний набор сохранён.',
  invalid_window: 'Не удалось определить период загрузки.',
  publication_failed: 'Не удалось безопасно применить полный набор.',
  outside_instrument_life: 'Период вне срока обращения инструмента.',
  future_period: 'Период ещё не наступил.',
  non_trading_days: 'В периоде нет подтверждённых торговых дней.',
};

function renderReport(report) {
  const out = $('refresh-data-status');
  if (out) out.textContent = report?.message || '';
  const list = $('refresh-data-details');
  const details = $('refresh-data-report');
  if (!list || !details) return;
  const failed = (report?.segments || []).filter(item => !item.obtained);
  const excluded = [...(report?.excluded_nature || []), ...(report?.excluded_no_data || []), ...(report?.excluded_history_support || [])];
  const warnings = (report?.segments || []).filter(item => item.obtained && item.reason_code && item.reason_code !== 'ok');
  const rows = [...failed, ...excluded, ...warnings, ...(report?.candle_session_warnings || [])];
  if (report?.reason_code) rows.unshift({ id: 'Применение', reason_code: report.reason_code });
  list.replaceChildren(...rows.map(item => {
    const code = item.reason_code || item.reason;
    return el('li', '', `${item.id}: ${REASONS[code] || 'Требуется проверка данных.'}${item.donor_secid ? ': ' + item.donor_secid : ''} (${code})${item.detail ? ` — ${item.detail}` : ''}`);
  }));
  details.hidden = rows.length === 0;
  const retry = $('retry-missing-data');
  const hint = $('refresh-data-resume');
  const canRetry = report?.status === 'failed' && failed.length > 0;
  if (retry) {
    retry.hidden = !canRetry;
    retry.textContent = `Повторить загрузку недостающих данных (${failed.length})`;
  }
  if (hint) {
    hint.hidden = !canRetry;
    hint.textContent = 'Повторно загружаются недостающие файлы. Полная проверка выполняется перед применением. Повреждённые сегменты будут отмечены для следующей повторной загрузки. Изменения применятся только после получения всего обязательного набора.';
  }
}

function updateDisabled() {
  for (const id of ['refresh-all-data', 'retry-missing-data']) {
    const btn = $(id);
    if (btn) btn.disabled = !!controller || refreshBlocked;
  }
}

export async function syncRefreshButtonStatus({ preserveReport = false } = {}) {
  const btn = $('refresh-all-data');
  if (!btn || controller) return;
  const request = generations.status.next();
  refreshBlocked = true;
  updateDisabled();
  if (!preserveReport) $('refresh-data-status').textContent = 'Проверка состояния обновления…';
  try {
    const info = await api('/api/data/refresh/status');
    if (!generations.status.isCurrent(request) || controller) return;
    refreshBlocked = !!info.running || !!info.offline_only;
    updateDisabled();
    if (!preserveReport) renderReport(info.last_report);
    if (info.offline_only) $('refresh-data-status').textContent = 'Обновление отключено: офлайн-режим';
    else if (info.running) $('refresh-data-status').textContent = 'Обновление уже выполняется. Откройте настройки позже, чтобы проверить результат.';
    const checked = info.last_report?.last_successful_check;
    $('refresh-data-checked').textContent = checked
      ? `Последняя успешная проверка: ${new Date(checked).toLocaleString('ru-RU')}`
      : 'Успешная проверка обновлений ещё не выполнялась.';
    const cov = info.coverage;
    $('refresh-data-coverage').textContent = cov
      ? `Пары с доступными дневными свечами: ${cov.pairs_ready} из ${cov.pairs_total}. Последняя дата среди часовых рядов: ${cov.h1_till || '—'}. Покрытие отдельных рядов различается.${cov.contracts_missing?.length ? ` Неполные спецификации: ${cov.contracts_missing.join(', ')}. Расчёт этих контрактов недоступен.` : ''}` : '';
  } catch (_) {
    if (!generations.status.isCurrent(request) || controller) return;
    refreshBlocked = true;
    updateDisabled();
    $('refresh-data-status').textContent += ' Не удалось проверить состояние обновления. Откройте настройки повторно.';
  }
}

export function bindDataRefresh(onApplied) {
  $('cancel-refresh-data')?.addEventListener('click', () => controller?.abort());
  const startRefresh = async () => {
    if (controller || refreshBlocked) return;
    const cancel = $('cancel-refresh-data');
    const out = $('refresh-data-status');
    generations.status.next();
    controller = new AbortController();
    updateDisabled();
    cancel.hidden = false;
    $('refresh-data-report').hidden = true;
    out.textContent = 'Проверка обязательного набора…';
    try {
      const report = await apiStream('/api/data/refresh', {}, controller.signal, ev => {
        out.textContent = `${ev.label || 'Обновление данных…'}${ev.percent ? ` · ${ev.percent}%` : ''}`;
      });
      renderReport(report);
      if (report.last_successful_check) {
        $('refresh-data-checked').textContent = `Последняя успешная проверка: ${new Date(report.last_successful_check).toLocaleString('ru-RU')}`;
      }
      if (report.applied) $('refresh-data-coverage').textContent = 'Обновление сведений о покрытии…';
      if (report.applied) {
        try { await onApplied(); }
        catch (_) { out.textContent += ' Данные сохранены, но каталог не удалось обновить. Обновите страницу.'; }
      }
    } catch (err) {
      out.textContent = err.name === 'AbortError'
        ? 'Запрошена отмена. Уже завершённое применение не откатывается; проверьте состояние повторно.'
        : 'Не удалось завершить запрос. Сохранённые данные доступны; проверьте состояние перед повтором.';
    } finally {
      controller = null;
      updateDisabled();
      cancel.hidden = true;
      await syncRefreshButtonStatus({ preserveReport: true });
    }
  };
  $('refresh-all-data')?.addEventListener('click', startRefresh);
  $('retry-missing-data')?.addEventListener('click', startRefresh);
}
