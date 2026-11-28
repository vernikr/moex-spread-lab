import { $, api, apiStream, el } from './dom.js';

let controller = null;
const REASONS = {
  tls_error: 'Не удалось проверить сертификат MOEX. Проверьте системное хранилище доверенных сертификатов; проверка TLS не отключается.',
  retryable: 'MOEX временно недоступна или ограничила частоту запросов. Повторите позже.',
  source_refused: 'MOEX отказала в доступе к данным.',
  not_exists: 'Источник не предоставляет необходимую историю.',
  empty_response: 'MOEX вернула пустой ответ. Наличие истории не подтверждено.',
  invalid_data: 'Полученные данные не прошли проверку.',
  seal_mismatch: 'Не удалось проверить защищённый часовой архив. Требуется восстановление его целостности.',
  seal_active: 'Защищённый часовой архив активен. Для обновления требуется его подготовка.',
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
  const excluded = [...(report?.excluded_nature || []), ...(report?.excluded_no_data || [])];
  const rows = [...failed, ...excluded];
  if (report?.reason_code) rows.unshift({ id: 'Применение', reason_code: report.reason_code });
  list.replaceChildren(...rows.map(item => {
    const code = item.reason_code || item.reason;
    return el('li', '', `${item.id}: ${REASONS[code] || 'Требуется проверка данных.'} (${code})`);
  }));
  details.hidden = rows.length === 0;
  const btn = $('refresh-all-data');
  if (btn) btn.textContent = report?.status === 'failed' ? 'Повторить обновление всех данных' : 'Обновить все данные';
}

export async function syncRefreshButtonStatus() {
  const btn = $('refresh-all-data');
  if (!btn) return;
  try {
    const info = await api('/api/data/refresh/status');
    btn.disabled = !!controller || !!info.running || info.offline_only || !!info.restriction;
    if (controller) return;
    renderReport(info.last_report);
    if (info.offline_only) $('refresh-data-status').textContent = 'Обновление отключено: офлайн-режим';
    else if (info.restriction) $('refresh-data-status').textContent = `${REASONS[info.restriction]} Сохранённые данные не изменены.`;
    else if (info.running) $('refresh-data-status').textContent = 'Обновление уже выполняется. Откройте настройки позже, чтобы проверить результат.';
    const checked = info.last_report?.last_successful_check;
    $('refresh-data-checked').textContent = checked
      ? `Последняя успешная проверка: ${new Date(checked).toLocaleString('ru-RU')}`
      : 'Успешная проверка обновлений ещё не выполнялась.';
    const cov = info.coverage;
    $('refresh-data-coverage').textContent = cov
      ? `Пары с доступными дневными данными: ${cov.pairs_ready} из ${cov.pairs_total}. Последняя дата среди часовых рядов: ${cov.h1_till || '—'}. Покрытие отдельных рядов различается.` : '';
  } catch (_) {
    $('refresh-data-status').textContent = 'Не удалось проверить состояние обновления. Откройте настройки повторно.';
  }
}

export function bindDataRefresh(onApplied) {
  $('cancel-refresh-data')?.addEventListener('click', () => controller?.abort());
  $('refresh-all-data')?.addEventListener('click', async () => {
    if (controller) return;
    const btn = $('refresh-all-data');
    const cancel = $('cancel-refresh-data');
    const out = $('refresh-data-status');
    controller = new AbortController();
    btn.disabled = true;
    cancel.hidden = false;
    $('refresh-data-report').hidden = true;
    out.textContent = 'Проверка обязательного набора…';
    try {
      const report = await apiStream('/api/data/refresh', {}, controller.signal, ev => {
        out.textContent = `${ev.label || 'Обновление данных…'}${ev.percent ? ` · ${ev.percent}%` : ''}`;
      });
      renderReport(report);
      if (report.applied) await onApplied();
    } catch (err) {
      out.textContent = err.name === 'AbortError'
        ? 'Запрошена отмена. Уже завершённое применение не откатывается; проверьте состояние повторно.'
        : 'Не удалось завершить запрос. Сохранённые данные доступны; проверьте состояние перед повтором.';
    } finally {
      controller = null;
      btn.disabled = false;
      cancel.hidden = true;
    }
  });
}
