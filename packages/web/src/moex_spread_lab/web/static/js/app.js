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
import { $, bindBackdropClose, el, status } from './dom.js';
import { api, apiStream } from './http.js';
import { finishProgress, startProgress, startWaiting, updateProgressChannel } from './progress.js';
import { fmt, signed } from './format.js';
import { EVENTS, emit, on } from './events.js';
import { generations } from './generation.js';
import { copyRunId, downloadCsv, renderPeriodResult, renderEvidence, renderSummary, renderTable, toggleSummaryBlock } from './ledger.js';
import { buildPicker, findAvailableBranch, openBranch } from './picker.js';
import { initLayoutResizers } from './layout.js';
import { paintPlateaus } from './plateau-lamps.js';
import { bindSearchButton } from './search-tuning.js';
import { bindSettings, installTimeframeOptions, refreshGlobalSettings, setPreferences } from './settings-modal.js';
import { executionSettingsKey } from './settings-identity.js';
import {
  currentPair,
  installStrategyRegistry,
  pairAvailability,
  pairUnavailable,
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
  const generation = generations.analysis.next();
  state.proofController?.abort();
  state.proofController = null;
  finishProgress('chart');
  tuneButton();
  if (!state.tuning) tuneState('');
  paintPlateaus();
  return generation;
}

function scheduleShow(delay = SCHEDULE_DELAY_MS) {
  invalidateProof();
  state.autoRunTimer = setTimeout(() => {
    state.autoRunTimer = null;
    void show();
  }, delay);
}

function renderEmptyProof(chartContent, ledgerContent) {
  $('period-result').hidden = true;
  $('chart-scope').textContent = 'Вся история';
  state.payload = null;
  state.selectedTrade = null;
  destroyCharts();
  const chartTip = $('tip');
  chartTip.style.display = 'none';
  $('charts').replaceChildren(chartContent, chartTip);
  const notes = $('notes');
  notes.textContent = '';
  $('ledger-table').replaceChildren(ledgerContent, notes);
  $('evidence').classList.remove('show');
  $('flags').replaceChildren();
  $('tiles').replaceChildren();
  applyNormHint();
}

function showShortfallState(pair) {
  invalidateProof();
  const makeBanner = () =>
    buildShortfallBanner(pair, {
      onSwitchToDaily: () => emit(EVENTS.SWITCH_TIMEFRAME, '1d'),
      onHowToLoad: diag => emit(EVENTS.HOW_TO_LOAD, diag),
    });
  const chartBanner = makeBanner();
  chartBanner.id = 'charts-empty';
  renderEmptyProof(chartBanner, makeBanner());
}

function emptyProof(message) {
  const createEmpty = () => el('div', 'empty', message);
  const chartEmpty = createEmpty();
  chartEmpty.id = 'charts-empty';
  renderEmptyProof(chartEmpty, createEmpty());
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

function resolvePlan(fromSearch, inspectOnly) {
  const generation = invalidateProof(fromSearch);
  const plan = chartPlan();
  const request = plan.req;
  const epoch = state.datasetEpoch;
  const fresh = () => generations.analysis.isCurrent(generation) && epoch === state.datasetEpoch;
  state.chartKey = plan.key;
  state.chartWithLamps = !state.checked.size;
  state.inspecting = inspectOnly || (state.leafId && !state.leaves.get(state.leafId)?.enabled);
  $('inspect-prices').hidden = !state.leafId || !state.leaves.get(state.leafId)?.enabled;
  $('inspect-prices').textContent = state.inspecting ? 'Вернуться к расчёту' : 'Вся ценовая история';
  const inspectingLeaf = Boolean(state.leafId && state.inspecting);
  const selected = inspectingLeaf ? false : hasSelection();
  const message = inspectingLeaf || plan.common
    ? ''
    : !selected
      ? `Для выбранного инструмента: ${pairUnavailable(pairAvailability(currentPair()), activeStrategyName())}.`
      : invalidForm();
  return { plan, request, epoch, fresh, message, selected, leafId: state.leafId, inspecting: state.inspecting };
}

function inspectWindow(context) {
  const leaf = state.leaves.get(context.leafId);
  emptyProof('Загрузка доступных цен и сведений…');
  if (!leaf.enabled && diagnosticCode(leaf.meta) !== 'historical_fx_swap_unsupported') {
    $('charts').prepend(buildShortfallBanner(leaf.meta, {
      onSwitchToDaily: () => emit(EVENTS.SWITCH_TIMEFRAME, '1d'),
      onHowToLoad: diag => emit(EVENTS.HOW_TO_LOAD, diag),
    }));
  }
  paintPlateaus(null, 'Окно недоступно для финансового расчёта.');
  status('');
  return showWindowContext(leaf.target, context.fresh).catch(error => {
    if (context.fresh()) emptyProof(error.message);
  });
}

function handleInvalidPlan(context) {
  if (!context.message) return false;
  status(context.selected ? '' : context.message);
  paintPlateaus(null, context.message);
  if (context.selected && state.payload &&
      targetKey(state.payload.selection) === targetKey(context.request) &&
      executionSettingsKey(state.payload.evaluation) === executionSettingsKey(state.preferences)) {
    $('chart-scope').textContent = 'Последний корректный расчёт этого окна · параметры содержат ошибку';
  } else {
    emptyProof(context.message);
  }
  refreshWindowReadings();
  return true;
}

function beginProof(context) {
  context.controller = new AbortController();
  state.proofController = context.controller;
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
}

function updateProofProgress(context, event) {
  if (!context.fresh()) return;
  const ceiling = event.stage === 'prepare' ? PROGRESS_CHART_PREPARE_CEIL_PCT : PROGRESS_CHART_RUN_CEIL_PCT;
  updateProgressChannel(
    'chart',
    event.percent || 0,
    event.label || 'Расчёт окна…',
    ceiling,
    event.stage === 'run' ? PROGRESS_CHART_TAU_MS : PROGRESS_PLATEAU_IDLE_TAU_MS,
  );
}

function paintPrimaryProof(context, proof) {
  if (!context.fresh()) return false;
  if (executionSettingsKey(proof.evaluation) !== executionSettingsKey(state.preferences)) {
    context.controller.abort();
    void refreshGlobalSettings(true);
    return false;
  }
  state.payload = proof;
  cacheWindowProof(context.request, proof, context.plan.common);
  state.selectedTrade = null;
  state.dayClick = { day: null, index: 0 };
  switchTab('charts');
  void render();
  context.primaryShown = true;
  status('');
  return true;
}

async function runProof(context) {
  const proof = await apiStream(
    '/api/proof/run',
    { ...context.request, include_plateau: false, dataset_epoch: context.epoch },
    context.controller.signal,
    event => updateProofProgress(context, event),
  );
  return paintPrimaryProof(context, proof) ? proof : null;
}

async function runPlateau(context, proof) {
  if (!state.chartWithLamps) return { profile: null };
  paintPlateaus(null, 'Оценка устойчивости…');
  const profile = await apiStream(
    '/api/proof/plateau',
    { ...context.request, scope: 'single', dataset_epoch: context.epoch },
    context.controller.signal,
    event => {
      if (!context.fresh()) return;
      updateProgressChannel(
        'chart',
        event.percent || 0,
        event.label || 'Оценка устойчивости…',
        PROGRESS_CHART_PLATEAU_CEIL_PCT,
        PROGRESS_PLATEAU_IDLE_TAU_MS,
      );
      paintPlateaus(null, `${event.label || 'Оценка устойчивости…'} (${Math.round(event.percent || 0)}%)`);
    },
  );
  if (!context.fresh() || state.payload?.run_id !== proof.run_id) return null;
  if (executionSettingsKey(profile) !== executionSettingsKey(state.preferences)) {
    void refreshGlobalSettings(true);
    return null;
  }
  return { profile };
}

function paint(context, result) {
  if (result.profile) {
    state.payload = { ...state.payload, plateau: result.profile.plateau };
    paintPlateaus(result.profile.plateau);
  } else {
    paintPlateaus();
  }
  if (context.fresh()) status('');
}

async function handleProofError(context, error) {
  if (!context.fresh()) return;
  status(error.message);
  paintPlateaus(null, error.message);
  if (context.primaryShown) return;
  emptyProof('Финансовый расчёт недоступен. Загружаются доступные цены…');
  try {
    const target = state.leaves.get(context.leafId)?.target;
    if (!target) throw new Error('window left the catalog');
    await showWindowContext(target, context.fresh);
  } catch (contextError) {
    if (context.fresh()) emptyProof('Финансовый расчёт и локальные цены недоступны.');
  }
}

function finishProof(context) {
  if (!context.fresh()) return;
  state.proofController = null;
  finishProgress('chart');
  tuneButton();
  refreshWindowReadings();
}

async function show(fromSearch = false, inspectOnly = false) {
  const context = resolvePlan(fromSearch, inspectOnly);
  if (context.leafId && context.inspecting) {
    await inspectWindow(context);
    return;
  }
  if (handleInvalidPlan(context)) return;
  beginProof(context);
  try {
    const proof = await runProof(context);
    if (!proof || !context.fresh()) return;
    const plateau = await runPlateau(context, proof);
    if (!plateau || !context.fresh()) return;
    paint(context, plateau);
  } catch (error) {
    await handleProofError(context, error);
  } finally {
    finishProof(context);
  }
}

$('inspect-prices').addEventListener('click', () => void show(false, !state.inspecting));
on(EVENTS.SCHEDULE, e => scheduleShow(e.detail));
on(EVENTS.INVALIDATE, () => invalidateProof());
on(EVENTS.STALE_SETTINGS, () => void refreshGlobalSettings(true));
let recoveringEpoch = false;
on(EVENTS.STALE_EPOCH, async () => {
  if (recoveringEpoch) return;
  recoveringEpoch = true;
  try { await refreshGlobalSettings(true); }
  finally { recoveringEpoch = false; }
});
on(EVENTS.UNAVAILABLE, e => showShortfallState(e.detail?.pair || null));
on(EVENTS.HOW_TO_LOAD, e => {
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

initLayoutResizers();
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
    $('ledger-position-only').addEventListener('change', () => { if (state.payload) renderTable(); });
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
