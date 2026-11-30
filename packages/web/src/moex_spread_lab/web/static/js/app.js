import { applyNormHint, buildCharts, destroyCharts, fitChartsToVisibleArea } from './charts.js';
import { buildShortfallBanner, intakeCommandFor } from './data-reasons.js';
import { $, api, apiStream, bindBackdropClose, el, finishProgress, fmt, signed, startProgress, startWaiting, status, updateProgressChannel } from './dom.js';
import { copyRunId, downloadCsv, renderPeriodResult, renderEvidence, renderSummary, renderTable, toggleSummaryBlock } from './ledger.js';
import { buildPicker, findAvailableBranch, initColumnResizers, openBranch } from './picker.js';
import { paintPlateaus } from './plateau-lamps.js';
import { bindSearchButton } from './search-tuning.js';
import { bindSettings, installTimeframeOptions, refreshGlobalSettings, setPreferences } from './settings-modal.js';
import {
  currentPair,
  installStrategyRegistry,
  pairAvailability,
  pairUnavailable,
  settingsKey,
  state,
  supportsCalendar,
  targetKey,
} from './state.js';
import { bindStrategyGlobalListeners } from './strategy-form.js';
import {
  activeStrategyName,
  cancelSearch,
  chartPlan,
  hasSelection,
  invalidForm,
  sharedRequest,
  tuneButton,
  tuneState,
} from './strategy-plans.js';
import { cacheWindowProof, paintWindowReadings, refreshWindowReadings, stopWindowReadings } from './window-table.js';

function switchTab(which) {
  $('tab-charts').classList.toggle('active', which === 'charts');
  $('tab-table').classList.toggle('active', which === 'table');
  $('tabpage-charts').classList.toggle('hidden', which !== 'charts');
  $('tabpage-table').classList.toggle('hidden', which !== 'table');
  if (which === 'charts') void fitChartsToVisibleArea();
}

function invalidateProof(fromSearch = false) {
  if (!fromSearch && !state.searchUsesChecks) cancelSearch();
  stopWindowReadings();
  if (state.catalog && state.leafId) paintWindowReadings();
  clearTimeout(state.autoRunTimer);
  state.autoRunTimer = null;
  state.analysisRequestId++;
  state.proofController?.abort();
  state.proofController = null;
  finishProgress('chart');
  tuneButton();
  if (!state.tuning) tuneState('');
  paintPlateaus();
}

function scheduleShow(delay = 90) {
  invalidateProof();
  state.autoRunTimer = setTimeout(() => {
    state.autoRunTimer = null;
    void show();
  }, delay);
}

function showShortfallState(pair) {
  invalidateProof();
  $('period-result').hidden = true;
  $('chart-scope').textContent = 'Вся история';
  state.payload = null;
  state.selectedTrade = null;
  destroyCharts();
  const makeBanner = () =>
    buildShortfallBanner(pair, {
      onSwitchToDaily: () => document.dispatchEvent(new CustomEvent('moex:switch-timeframe', { detail: '1d' })),
      onHowToLoad: diag => document.dispatchEvent(new CustomEvent('moex:how-to-load', { detail: diag })),
    });
  const banner = makeBanner();
  banner.id = 'charts-empty';
  const chartTip = $('tip');
  chartTip.style.display = 'none';
  $('charts').replaceChildren(banner, chartTip);
  const notes = $('notes');
  notes.textContent = '';
  $('ledger-table').replaceChildren(makeBanner(), notes);
  $('evidence').classList.remove('show');
  $('flags').replaceChildren();
  $('tiles').replaceChildren();
  applyNormHint();
}

function emptyProof(message) {
  $('period-result').hidden = true;
  $('chart-scope').textContent = 'Вся история';
  state.payload = null;
  state.selectedTrade = null;
  destroyCharts();
  const empty = Object.assign(el('div', 'empty', message), { id: 'charts-empty' });
  const chartTip = $('tip');
  chartTip.style.display = 'none';
  $('charts').replaceChildren(empty, chartTip);
  const notes = $('notes');
  notes.textContent = '';
  $('ledger-table').replaceChildren(el('div', 'empty', message), notes);
  $('evidence').classList.remove('show');
  $('flags').replaceChildren();
  $('tiles').replaceChildren();
  applyNormHint();
}

function render() {
  renderPeriodResult();
  renderEvidence();
  renderSummary();
  $('charts-empty')?.remove();
  const fit = buildCharts();
  renderTable();
  $('notes').textContent = state.payload.notes.join(' · ');
  applyNormHint();
  return fit;
}

async function show(fromSearch = false) {
  invalidateProof(fromSearch);
  const id = state.analysisRequestId;
  const plan = chartPlan();
  const request = plan.req;
  const fresh = () => id === state.analysisRequestId;
  state.chartKey = plan.key;
  state.chartWithLamps = !state.checked.size;
  const message = plan.common
    ? ''
    : !hasSelection()
      ? `Для выбранного инструмента: ${pairUnavailable(pairAvailability(currentPair()), activeStrategyName())}.`
      : invalidForm();
  if (message) {
    status(message);
    paintPlateaus(null, message);
    emptyProof(message);
    refreshWindowReadings();
    return;
  }
  const controller = new AbortController();
  state.proofController = controller;
  $('period-result').hidden = true;
  startProgress('chart', 'Запуск расчёта окна…', 8, 32, 900);
  status('');
  paintPlateaus(null, 'Выполняется расчёт…');
    // Asynchronous plateau fetch with AbortController + analysisRequestId protection
    if (state.chartWithLamps && next.result && next.result.run_id) {
      const plateauController = new AbortController();
      const plateauRequest = { 
        ...request, 
        include_plateau: true, 
        dataset_epoch: state.datasetEpoch, 
        analysisRequestId: next.result.run_id 
      };
      fetch('/api/proof/plateau', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(plateauRequest),
        signal: plateauController.signal
      })
      .then(r => r.json())
      .then(data => { 
        if (fresh() && data && !data.error) paintPlateaus(data, 'Готово'); 
      })
      .catch(err => { if (err.name !== 'AbortError' && fresh()) paintPlateaus(null, 'Ошибка плато'); });
      
      // Store controller to cancel if window switches
      state.plateauController = plateauController;
    }
  try {
    const next = await apiStream('/api/proof/run', { ...request, include_plateau: false, dataset_epoch: state.datasetEpoch }, controller.signal, ev => {
      if (!fresh()) return;
      const ceil = ev.stage === 'prepare' ? 32 : ev.stage === 'run' ? 56 : 95;
      updateProgressChannel('chart', ev.percent || 0, ev.label || 'Расчёт окна…', ceil, ev.stage === 'run' ? 900 : 0);
      paintPlateaus(null, `${ev.label || 'Выполняется расчёт…'} (${Math.round(ev.percent || 0)}%)`);
    });
    if (!fresh()) return;
    if (settingsKey(next.evaluation) !== settingsKey()) {
      void refreshGlobalSettings(true);
      return;
    }
    updateProgressChannel('chart', 96, 'Отрисовка графиков и таблицы…', 99, 300);
    state.payload = next;
    cacheWindowProof(request, next);
    state.selectedTrade = null;
    state.dayClick = { day: null, index: 0 };
    paintPlateaus(next.plateau);
    switchTab('charts');
    await render();
    if (fresh()) status('');
  } catch (e) {
    if (fresh()) {
      status(e.message);
      paintPlateaus(null, e.message);
      emptyProof('Нет результата для текущих параметров.');
    }
  } finally {
    if (fresh()) {
      state.proofController = null;
      finishProgress('chart');
      tuneButton();
      refreshWindowReadings();
    }
  }
}

document.addEventListener('moex:schedule', e => scheduleShow(e.detail));
document.addEventListener('moex:invalidate', () => invalidateProof());
document.addEventListener('moex:stale-settings', () => void refreshGlobalSettings(true));
document.addEventListener('moex:unavailable', e => showShortfallState(e.detail?.pair || null));
document.addEventListener('moex:how-to-load', e => {
  const dlg = $('how-to-load-dialog');
  if (!dlg) return;
  $('how-to-load-cmd').textContent = intakeCommandFor(e.detail);
  $('copy-intake-status').textContent = '';
  dlg.showModal();
});

(() => {
  const dlg = $('how-to-load-dialog');
  if (!dlg) return;
  $('close-how-to-load')?.addEventListener('click', () => dlg.close());
  bindBackdropClose(dlg, () => dlg.close());
  $('copy-intake-cmd')?.addEventListener('click', async () => {
    const cmd = $('how-to-load-cmd').textContent || '';
    try {
      await navigator.clipboard?.writeText(cmd);
      $('copy-intake-status').textContent = 'Команда скопирована.';
    } catch (_) {
      $('copy-intake-status').textContent = 'Не удалось скопировать автоматически.';
    }
  });
})();

Object.assign(window, {
  branches: state.branches,
  leaves: state.leaves,
  checked: state.checked,
  windowReadings: state.windowReadings,
  refreshWindowReadings,
  renderPeriodResult,
  sharedRequest,
  targetKey,
  signed,
  fmt,
});
Object.defineProperties(window, {
  payload: { get: () => state.payload, configurable: true },
  leafId: { get: () => state.leafId, configurable: true },
});

initColumnResizers();
bindSettings(show);

(async () => {
  const pending = new Set(['каталог', 'настройки', 'стратегии', 'интервалы']);
  const load = async (path, label, optional = false) => {
    const start = performance.now();
    try { return await api(path); }
    catch (error) { if (!optional) throw error; return null; }
    finally {
      performance.measure(`boot:${path}`, { start, end: performance.now() });
      pending.delete(label);
      if (pending.size) startWaiting('boot', `Ожидание: ${[...pending].join(', ')}…`);
    }
  };
  startWaiting('boot', 'Загрузка каталога и настроек…');
  try {
    const [settings, c, strategiesRegistry, timeframes] = await Promise.all([
      load('/api/settings', 'настройки', true),
      load('/api/proof/catalog', 'каталог'),
      load('/api/strategies', 'стратегии', true),
      load('/api/timeframes', 'интервалы', true),
    ]);
    updateProgressChannel('boot', 74, 'Построение списка инструментов…', 78, 200);
    if (strategiesRegistry) installStrategyRegistry(strategiesRegistry);
    installTimeframeOptions(timeframes || c.timeframes || []);
    if (settings) setPreferences(settings);
    $('open-settings').disabled = false;
    state.catalog = c;
    if (c.error) {
      status(`Кэш календарей недоступен: ${c.error}. Пары работают как обычно.`);
    } else {
      status(`${(c.assets || []).length} календарных активов · ${(c.pair_screen?.pairs || []).length} пар в реестре · кэш до ${c.till || '—'}`, true);
      void api('/api/proof/coverage').then(coverage => {
        if (state.catalog === c && typeof coverage?.pairs_total === 'number') {
          status(`Дневные свечи: ${coverage.pairs_ready} из ${coverage.pairs_total} пар · часовые до ${coverage.h1_till || '—'}${coverage.contracts_missing?.length ? ` · неполные спецификации: ${coverage.contracts_missing.length}` : ''}`, true);
        }
      }).catch(() => {});
    }
    buildPicker();
    bindStrategyGlobalListeners();
    bindSearchButton(show);
    $('toggle-summary').addEventListener('click', toggleSummaryBlock);
    $('copy-runid').addEventListener('click', copyRunId);
    $('download-csv').addEventListener('click', downloadCsv);
    $('tab-charts').addEventListener('click', () => switchTab('charts'));
    $('tab-table').addEventListener('click', () => switchTab('table'));
    $('norm').addEventListener('change', () => {
      applyNormHint();
      if (state.payload) buildCharts();
    });
    applyNormHint();

    const q = new URLSearchParams(location.search);
    const kind = q.get('universe');
    const pair = q.get('pair');
    const desired =
      kind === 'calendar_native' && supportsCalendar(state.preferences.timeframe)
        ? 'calendar_native|' + q.get('asset')
        : kind === 'pair_screen'
          ? 'pair_screen|' + pairAvailability(pair)?.near
          : null;
    const targetBranchKey = findAvailableBranch(desired);
    if (targetBranchKey) {
      const opened = openBranch(targetBranchKey, pair, q.get('strategy'), false);
      finishProgress('boot');
      if (opened) void show();
    } else {
      const fallbackMeta = (pair && pairAvailability(pair)) || state.catalog?.pair_screen?.pairs?.[0] || null;
      finishProgress('boot');
      showShortfallState(fallbackMeta);
    }
  } catch (e) {
    finishProgress('boot');
    $('open-settings').disabled = false;
    status(e.message);
  }
})();
