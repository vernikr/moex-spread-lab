import {
  PROGRESS_BOOT_TOOLS_CEIL_PCT,
  PROGRESS_BOOT_TOOLS_PCT,
  PROGRESS_BOOT_TOOLS_TAU_MS,
  PROGRESS_CHART_PLATEAU_CEIL_PCT,
  PROGRESS_CHART_PREPARE_CEIL_PCT,
  PROGRESS_CHART_RUN_CEIL_PCT,
  PROGRESS_CHART_TAU_MS,
  PROGRESS_FAST_RESERVE_PCT,
  PROGRESS_PLATEAU_IDLE_TAU_MS,
  SCHEDULE_DELAY_MS,
} from './constants.js';
import { applyNormHint, buildCharts, destroyCharts, fitChartsToVisibleArea } from './charts.js';
import { buildShortfallBanner, diagnosticCode, intakeCommandFor } from './data-reasons.js';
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
import { showWindowContext } from './window-context.js';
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

function scheduleShow(delay = SCHEDULE_DELAY_MS) {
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

async function show(fromSearch = false, inspectOnly = false) {
  invalidateProof(fromSearch);
  const id = state.analysisRequestId;
  const plan = chartPlan();
  const request = plan.req;
  const epoch = state.datasetEpoch;
  const fresh = () => id === state.analysisRequestId && epoch === state.datasetEpoch;
  state.chartKey = plan.key;
  state.chartWithLamps = !state.checked.size;
  state.inspecting = inspectOnly || (state.leafId && !state.leaves.get(state.leafId)?.enabled);
  $('inspect-prices').hidden = !state.leafId || !state.leaves.get(state.leafId)?.enabled;
  $('inspect-prices').textContent = state.inspecting ? 'Вернуться к расчёту' : 'Вся ценовая история';
  if (state.leafId && state.inspecting) {
    emptyProof('Загрузка доступных цен и сведений…');
    const meta = state.leaves.get(state.leafId).meta;
    if (!state.leaves.get(state.leafId)?.enabled && diagnosticCode(meta) !== 'historical_fx_swap_unsupported') {
      $('charts').prepend(buildShortfallBanner(meta, {
        onSwitchToDaily: () => document.dispatchEvent(new CustomEvent('moex:switch-timeframe', { detail: '1d' })),
        onHowToLoad: diag => document.dispatchEvent(new CustomEvent('moex:how-to-load', { detail: diag })),
      }));
    }
    paintPlateaus(null, 'Окно недоступно для финансового расчёта.');
    status('');
    try {
      await showWindowContext(state.leaves.get(state.leafId).target, fresh);
    } catch (error) {
      if (fresh()) emptyProof(error.message);
    }
    return;
  }
  const message = plan.common
    ? ''
    : !hasSelection()
      ? `Для выбранного инструмента: ${pairUnavailable(pairAvailability(currentPair()), activeStrategyName())}.`
      : invalidForm();
  if (message) {
    status(hasSelection() ? '' : message);
    paintPlateaus(null, message);
    if (hasSelection() && state.payload &&
        targetKey(state.payload.selection) === targetKey(request) &&
        settingsKey(state.payload.evaluation) === settingsKey()) {
      $('chart-scope').textContent = 'Последний корректный расчёт этого окна · параметры содержат ошибку';
    } else {
      emptyProof(message);
    }
    refreshWindowReadings();
    return;
  }
  const controller = new AbortController();
  state.proofController = controller;
  $('period-result').hidden = true;
  startProgress(
    'chart',
    'Запуск расчёта окна…',
    PROGRESS_FAST_RESERVE_PCT,
    PROGRESS_CHART_PREPARE_CEIL_PCT,
    PROGRESS_CHART_TAU_MS,
  );
  status('');
  paintPlateaus(null, 'Выполняется расчёт…');
  let primaryShown = false;
  const showPrimary = next => {
    if (!fresh()) return false;
    if (settingsKey(next.evaluation) !== settingsKey()) {
      controller.abort();
      void refreshGlobalSettings(true);
      return false;
    }
    state.payload = next;
    cacheWindowProof(request, next, plan.common);
    state.selectedTrade = null;
    state.dayClick = { day: null, index: 0 };
    switchTab('charts');
    void render();
    primaryShown = true;
    status('');
    return true;
  };
  try {
    const next = await apiStream('/api/proof/run', { ...request, include_plateau: false, dataset_epoch: epoch }, controller.signal, ev => {
      if (!fresh()) return;
      // Preparation may only claim its own share of the bar; the fit stage owns the rest,
      // which is why the ceiling switches by stage instead of following the raw percentage.
      const ceil = ev.stage === 'prepare' ? PROGRESS_CHART_PREPARE_CEIL_PCT : PROGRESS_CHART_RUN_CEIL_PCT;
      updateProgressChannel(
        'chart',
        ev.percent || 0,
        ev.label || 'Расчёт окна…',
        ceil,
        ev.stage === 'run' ? PROGRESS_CHART_TAU_MS : PROGRESS_PLATEAU_IDLE_TAU_MS,
      );
    });
    if (!fresh() || !showPrimary(next)) return;
    if (state.chartWithLamps) {
      paintPlateaus(null, 'Оценка устойчивости…');
      const profile = await apiStream('/api/proof/plateau', { ...request, scope: 'single', dataset_epoch: epoch }, controller.signal, ev => {
        if (!fresh()) return;
        updateProgressChannel(
          'chart',
          ev.percent || 0,
          ev.label || 'Оценка устойчивости…',
          PROGRESS_CHART_PLATEAU_CEIL_PCT,
          PROGRESS_PLATEAU_IDLE_TAU_MS,
        );
        paintPlateaus(null, `${ev.label || 'Оценка устойчивости…'} (${Math.round(ev.percent || 0)}%)`);
      });
      if (!fresh() || state.payload?.run_id !== next.run_id) return;
      if (settingsKey(profile) !== settingsKey()) {
        void refreshGlobalSettings(true);
        return;
      }
      state.payload = { ...state.payload, plateau: profile.plateau };
      paintPlateaus(profile.plateau);
    } else {
      paintPlateaus();
    }
    if (fresh()) status('');
  } catch (e) {
    if (fresh()) {
      status(e.message);
      paintPlateaus(null, e.message);
      if (!primaryShown) {
        emptyProof('Финансовый расчёт недоступен. Загружаются доступные цены…');
        try {
          const target = state.leaves.get(state.leafId)?.target;
          if (!target) throw new Error('window left the catalog');
          await showWindowContext(target, fresh);
        } catch (contextError) {
          if (fresh()) emptyProof('Финансовый расчёт и локальные цены недоступны.');
        }
      }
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

$('inspect-prices').addEventListener('click', () => void show(false, !state.inspecting));
document.addEventListener('moex:schedule', e => scheduleShow(e.detail));
document.addEventListener('moex:invalidate', () => invalidateProof());
document.addEventListener('moex:stale-settings', () => void refreshGlobalSettings(true));
let recoveringEpoch = false;
document.addEventListener('moex:stale-epoch', async () => {
  if (recoveringEpoch) return;
  recoveringEpoch = true;
  try { await refreshGlobalSettings(true); }
  finally { recoveringEpoch = false; }
});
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
  startWaiting('boot', 'Загрузка каталога и настроек…');
  try {
    const start = performance.now();
    let boot;
    try { boot = await api('/api/bootstrap'); }
    finally { performance.measure('boot:/api/bootstrap', { start, end: performance.now() }); }
    const { settings, catalog: c, strategies: strategiesRegistry, timeframes, coverage, dataset_epoch: epoch } = boot;
    updateProgressChannel(
      'boot',
      PROGRESS_BOOT_TOOLS_PCT,
      'Построение списка инструментов…',
      PROGRESS_BOOT_TOOLS_CEIL_PCT,
      PROGRESS_BOOT_TOOLS_TAU_MS,
    );
    if (strategiesRegistry) installStrategyRegistry(strategiesRegistry);
    installTimeframeOptions(timeframes || c.timeframes || []);
    if (settings) setPreferences(settings);
    $('open-settings').disabled = false;
    state.catalog = c;
    state.datasetEpoch = epoch;
    if (c.error) {
      status(`Кэш календарей недоступен: ${c.error}. Пары работают как обычно.`);
    } else if (typeof coverage?.pairs_total === 'number') {
      status(`Дневные свечи: ${coverage.pairs_ready} из ${coverage.pairs_total} пар · часовые до ${coverage.h1_till || '—'}${coverage.contracts_missing?.length ? ` · неполные спецификации: ${coverage.contracts_missing.length}` : ''}`, true);
    } else {
      status(`${(c.assets || []).length} календарных активов · ${(c.pair_screen?.pairs || []).length} пар в реестре · кэш до ${c.till || '—'}`, true);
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
