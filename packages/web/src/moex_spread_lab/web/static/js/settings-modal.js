import {
  DEFAULT_VALIDATION_PERCENT_MAX,
  DEFAULT_OPTUNA_TRIALS,
  DEFAULT_OPTUNA_STARTUP_TRIALS,
  HEADER_OPTUNA_TRIALS_LABEL,
  HEADER_OPTUNA_TRIAL_CHOICES,
  HEADER_TIMEFRAME_LABELS,
  PARAM_INPUT_DECIMALS,
  PERCENT_BASE,
} from './constants.js';
import { bindDataRefresh, syncRefreshButtonStatus } from './data-refresh.js';
import { $, bindBackdropClose, el, status } from './dom.js';
import { api } from './http.js';
import { pct } from './format.js';
import { EVENTS, emit, on } from './events.js';
import { generations } from './generation.js';
import { buildPicker, findAvailableBranch, openBranch } from './picker.js';
import { refreshGroupProfile, stopProfile } from './plateau-lamps.js';
import {
  familyParameters,
  installStrategyRegistry,
  pairAvailability,
  state,
  supportsCalendar,
  targetKey,
} from './state.js';
import { allSettingsKey, executionSettingsKey } from './settings-identity.js';
import { applyToForm, fillStrategy, restoreForm, syncCalendarParams } from './strategy-form.js';
import { activeStrategyName, cancelSearch, clearGroup, currentRequest } from './strategy-plans.js';
import { stopWindowReadings } from './window-table.js';

const SETTINGS_EVENT_KEY = 'moex-proof-settings-updated';

function searchSettingFamilies() {
  const families = new Map();
  for (const strategy of state.strategies.values()) {
    if (!strategy.proof_enabled) continue;
    const familyId = strategy.family_id || strategy.id;
    const members = families.get(familyId) || [];
    members.push(strategy);
    families.set(familyId, members);
  }
  return [...families].map(([familyId, members]) => {
    const strategy = members.find(member => member.id === familyId) || members[0];
    return { familyId, strategy, members: [strategy, ...members.filter(member => member.id !== strategy.id)] };
  });
}

function familySearchValues(settings, family) {
  const result = {};
  for (const member of family.members) {
    const values = familyParameters(settings[member.id] || {}, member.id, family.strategy.id);
    for (const [name, value] of Object.entries(values)) {
      if (!Object.hasOwn(result, name)) result[name] = value;
    }
  }
  return result;
}

function familySearchBounds(settings, family) {
  const result = {};
  for (const member of family.members) {
    const bounds = settings[member.id] || {};
    for (const role of ['low', 'high']) {
      const values = Object.fromEntries(
        Object.entries(bounds)
          .filter(([, range]) => Object.hasOwn(range, role))
          .map(([name, range]) => [name, range[role]]),
      );
      const translated = familyParameters(values, member.id, family.strategy.id);
      for (const [name, value] of Object.entries(translated)) {
        const parameter = result[name] || (result[name] = {});
        if (!Object.hasOwn(parameter, role)) parameter[role] = value;
      }
    }
  }
  return result;
}

function expandFamilySearchSettings(payload, families) {
  for (const family of families) {
    const strategyId = family.strategy.id;
    const starts = payload.search_start_parameters[strategyId] || {};
    const bounds = payload.search_parameter_bounds[strategyId] || {};
    for (const member of family.members) {
      if (member.id === strategyId) continue;
      payload.search_start_parameters[member.id] = familyParameters(starts, strategyId, member.id);
      payload.search_parameter_bounds[member.id] = familyParameters(bounds, strategyId, member.id);
    }
  }
}

function setSegmentedTimeframe(id, silent = false) {
  const valid = state.timeframeOptions.some(item => item.id === id) ? id : state.timeframeOptions[0]?.id || '1d';
  const changed = state.selectedTimeframe !== valid;
  state.selectedTimeframe = valid;
  const group = $('global-timeframe');
  if (!group) return;
  group.dataset.value = valid;
  for (const btn of group.querySelectorAll('[role=radio]')) {
    const active = btn.dataset.value === valid;
    btn.classList.toggle('active', active);
    btn.setAttribute('aria-checked', String(active));
  }
  /* Review gen.1: the header switch is always visible, so a click must persist
   * the interval right away instead of waiting for the settings dialog. */
  if (changed && !silent) emit(EVENTS.SWITCH_TIMEFRAME, valid);
}

export function installTimeframeOptions(items) {
  if (!Array.isArray(items) || !items.length) return;
  state.timeframeOptions = items;
  const group = $('global-timeframe');
  group.replaceChildren(
    ...items.map((item, idx) => {
      const btn = Object.assign(el('button', 'seg-option', HEADER_TIMEFRAME_LABELS[item.id] || item.label), { type: 'button' });
      btn.setAttribute('role', 'radio');
      btn.setAttribute('aria-label', item.label);
      btn.dataset.value = item.id;
      btn.addEventListener('click', () => setSegmentedTimeframe(item.id));
      btn.addEventListener('keydown', e => {
        const btns = [...group.querySelectorAll('[role=radio]')];
        const delta = e.key === 'ArrowRight' || e.key === 'ArrowDown' ? 1 : e.key === 'ArrowLeft' || e.key === 'ArrowUp' ? -1 : 0;
        if (!delta || !btns.length) return;
        e.preventDefault();
        const nextBtn = btns[(idx + delta + btns.length) % btns.length];
        setSegmentedTimeframe(nextBtn.dataset.value);
        nextBtn.focus();
      });
      return btn;
    }),
  );
  setSegmentedTimeframe(state.preferences.timeframe, true);
}

/* The trial budget lives in the header as a fixed choice list: a combobox of
 * the four budget steps the review asked for, not a free number field. */
export function installSearchTrialChoices() {
  const select = $('global-optuna-trials');
  if (!select) return;
  select.replaceChildren(
    ...HEADER_OPTUNA_TRIAL_CHOICES.map(value => Object.assign(el('option', '', String(value)), { value: String(value) })),
  );
  const label = $('global-optuna-trials-label');
  if (label) label.textContent = HEADER_OPTUNA_TRIALS_LABEL;
}

function fallbackPair() {
  const pairs = state.catalog?.pair_screen?.pairs || [];
  return (
    pairs.find(r => Object.values(r.proof_strategies || {}).some(Boolean) || Object.values(r.strategies || {}).some(Boolean)) ||
    null
  );
}

/* Any persisted setting may trigger refresh; only execution fields invalidate a proof. */
export function preferencesDiffer(x) {
  return allSettingsKey(state.preferences) !== allSettingsKey(x);
}

export function setPreferences(x) {
  const changed = preferencesDiffer(x);
  state.preferences = {
    validation_percent: x.validation_percent,
    slippage_ticks: x.slippage_ticks,
    entry_volume_cap_percent: x.entry_volume_cap_percent,
    initial_capital_rub: x.initial_capital_rub,
    liquidity_period: x.liquidity_period || 'full',
    liquidity_timeframe: x.liquidity_timeframe || 'global',
    timeframe: x.timeframe || '1d',
    price_fill: x.price_fill || 'reference_same_bar',
    random_seed: Number(x.random_seed) || 0,
    optuna_trials: x.optuna_trials ?? DEFAULT_OPTUNA_TRIALS,
    search_start_parameters: structuredClone(x.search_start_parameters || {}),
    optuna_startup_trials: x.optuna_startup_trials ?? DEFAULT_OPTUNA_STARTUP_TRIALS,
    search_parameter_bounds: structuredClone(x.search_parameter_bounds || {}),
    margin_method: x.margin_method || 'constant_10pct_larger_leg',
  };
  setSegmentedTimeframe(state.preferences.timeframe, true);
  const trials = $('global-optuna-trials');
  if (trials) {
    const wanted = String(state.preferences.optuna_trials ?? DEFAULT_OPTUNA_TRIALS);
    trials.querySelector('[data-previous]')?.remove();
    if (![...trials.options].some(o => o.value === wanted)) {
      const previous = new Option(wanted, wanted, true, true);
      previous.disabled = true;
      previous.dataset.previous = 'true';
      trials.add(previous, 0);
    }
    trials.value = wanted;
  }
  $('global-margin-method').value = state.preferences.margin_method;
  const fillSel = $('global-fill');
  if (fillSel && [...fillSel.options].some(o => o.value === state.preferences.price_fill)) {
    fillSel.value = state.preferences.price_fill;
  }
  const p = state.preferences;
  $('global-capital').value = p.initial_capital_rub;
  if (changed) {
    state.windowReadings.clear();
    stopWindowReadings();
    cancelSearch();
    clearGroup();
    if (state.catalog && state.sharedStrategy) refreshGroupProfile(0);
    if (!supportsCalendar(p.timeframe) && state.universe === 'calendar_native' && state.catalog) {
      const candidate = fallbackPair();
      const branch = candidate && state.branches.get('pair_screen|' + candidate.near);
      if (branch) openBranch(branch.key, candidate.id, '', false);
    }
    if (state.catalog && state.leafId) {
      const values = currentRequest();
      if (state.universe === 'pair_screen') fillStrategy();
      else syncCalendarParams();
      if (activeStrategyName() === values.strategy) applyToForm(values);
      else if (state.universe === 'pair_screen') restoreForm();
    }
  }
  return changed;
}

function previewSplit() {
  const n = $('validation-percent');
  const v = n.valueAsNumber;
  $('split-preview').textContent = !n.validity.valid
    ? `Введите число от 0 до ${DEFAULT_VALIDATION_PERCENT_MAX}%.`
    : v === 0
      ? `Обучение — ${pct(PERCENT_BASE)}. Проверка отключена. Результат считается по всей истории обучения.`
      : `Обучение — ${pct(PERCENT_BASE - v)}, проверка — ${pct(v)}. Результат считается только по проверке.`;
  if (n.validity.valid) $('validation-range').value = v;
}

async function refreshCatalog() {
  let target = state.leaves.get(state.leafId)?.target;
  const oldBranch = state.branchId;
  const oldStrategy = activeStrategyName();
  const [nextCatalog, nextStrategies] = await Promise.all([
    api('/api/proof/catalog'),
    api('/api/strategies').catch(() => null),
  ]);
  if (nextStrategies) installStrategyRegistry(nextStrategies);
  const generationChanged = state.datasetEpoch !== nextCatalog.dataset_epoch;
  if (generationChanged) {
    stopWindowReadings();
    stopProfile();
    cancelSearch();
    state.windowReadings.clear();
    clearGroup();
    emit(EVENTS.INVALIDATE);
  }
  state.catalog = nextCatalog;
  state.datasetEpoch = nextCatalog.dataset_epoch;
  buildPicker();
  if (!supportsCalendar(state.preferences.timeframe) && target?.universe === 'calendar_native') {
    const candidate = fallbackPair();
    target = candidate ? { universe: 'pair_screen', pair: candidate.id } : null;
  }
  const targetLeaf = target ? state.leaves.get(targetKey(target)) : null;
  const preferredBranch = (targetLeaf?.enabled ? targetLeaf.branch : '') || oldBranch;
  const key = findAvailableBranch(preferredBranch);
  if (key) {
    const opened = openBranch(key, target?.pair || '', oldStrategy, false);
    if (generationChanged && state.sharedStrategy) refreshGroupProfile(0);
    return opened;
  }
  state.leafId = '';
  const fallbackMeta = (target?.pair && pairAvailability(target.pair)) || state.catalog?.pair_screen?.pairs?.[0] || null;
  emit(EVENTS.UNAVAILABLE, { pair: fallbackMeta });
  return false;
}

export async function refreshGlobalSettings(force = false) {
  if (state.savingSettings) return;
  const rev = generations.settings.next();
  try {
    const x = await api('/api/settings');
    if (!generations.settings.isCurrent(rev) || state.savingSettings) return;
    const changed = setPreferences(x);
    if (force && !changed && state.sharedStrategy) {
      stopProfile();
      refreshGroupProfile(0);
    }
    if (state.catalog && (changed || force)) {
      const hasAvailable = await refreshCatalog();
      if (hasAvailable) emit(EVENTS.SCHEDULE, 0);
    }
  } catch (e) {
    status(e.message);
  }
}

export function bindSettings(runShow) {
  const dlg = $('global-settings');
  const n = $('validation-percent');
  const slip = $('global-slippage');
  const vol = $('global-volume-cap');
  const capital = $('global-capital');
  const fill = $('global-fill');
  const seed = $('global-seed');
  const submit = $('apply-settings');
  capital.addEventListener('change', () => {
    if (capital.reportValidity() && capital.valueAsNumber !== state.preferences.initial_capital_rub) {
      void persistPreferences({ initial_capital_rub: capital.valueAsNumber }, runShow);
    }
  });
  capital.addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); capital.blur(); } });
  installSearchTrialChoices();
  const trials = $('global-optuna-trials');
  trials.value = String(state.preferences.optuna_trials ?? DEFAULT_OPTUNA_TRIALS);
  trials.addEventListener('change', () => {
    emit(EVENTS.SWITCH_OPTUNA_TRIALS, Number(trials.value));
  });
  fill.replaceChildren(
    ...[
      ['reference_same_bar', 'Справочное закрытие (тот же бар)'],
      ['next_open', 'Следующее открытие (прокси исполнения)'],
      ['next_close', 'Следующее закрытие'],
    ].map(([value, label]) => Object.assign(el('option', '', label), { value })),
  );
  fill.value = state.preferences.price_fill;
  $('open-settings').addEventListener('click', () => {
    const p = state.preferences;
    n.value = p.validation_percent;
    slip.value = p.slippage_ticks;
    vol.value = p.entry_volume_cap_percent;
    $('global-liquidity-period').value = p.liquidity_period;
    $('global-liquidity-timeframe').value = p.liquidity_timeframe;
    seed.value = p.random_seed;
    $('global-optuna-startup-trials').value = p.optuna_startup_trials;
    const starts = $('search-start-parameters');
    starts.replaceChildren();
    for (const family of searchSettingFamilies()) {
      const meta = family.strategy;
      const savedStarts = familySearchValues(p.search_start_parameters, family);
      const savedBounds = familySearchBounds(p.search_parameter_bounds, family);
      const group = el('fieldset');
      group.dataset.family = family.familyId;
      group.append(el('legend', '', meta.label));
      for (const spec of meta.parameters || []) {
        const label = el('label', '', spec.label || spec.name);
        const input = Object.assign(document.createElement('input'), {
          type: 'number', min: spec.min_value, max: spec.max_value, step: spec.step,
          value: savedStarts[spec.name] ?? spec.default, required: true,
        });
        input.dataset.strategy = meta.id;
        input.dataset.parameter = spec.name;
        input.dataset.role = 'start';
        label.append(input);
        group.append(label);
        for (const role of ['low', 'high']) {
          const boundLabel = el('label', '', `${spec.name} · ${role}`);
          const boundInput = Object.assign(document.createElement('input'), {
            type: 'number', min: spec.min_value, max: spec.max_value, step: spec.step,
            value: savedBounds[spec.name]?.[role] ?? (role === 'low' ? spec.min_value : spec.max_value), required: true,
          });
          boundInput.dataset.strategy = meta.id;
          boundInput.dataset.parameter = spec.name;
          boundInput.dataset.role = role;
          boundLabel.append(boundInput);
          group.append(boundLabel);
        }
      }
      starts.append(group);
    }
    setSegmentedTimeframe(p.timeframe);
    fill.value = p.price_fill;
    // A cancelled edit must not leak into a later save.
    const marginMethod = $('global-margin-method');
    if (marginMethod) marginMethod.value = p.margin_method;
    $('settings-error').textContent = '';
    previewSplit();
    void syncRefreshButtonStatus();
    dlg.showModal();
  });
  bindDataRefresh(async () => {
    if (state.catalog) {
      const hasAvailable = await refreshCatalog();
      if (hasAvailable) void runShow();
    }
  });
  $('cancel-settings').addEventListener('click', () => dlg.close());
  dlg.addEventListener('cancel', e => {
    if (state.savingSettings) e.preventDefault();
  });
  bindBackdropClose(dlg, () => dlg.close(), () => state.savingSettings);
  $('validation-range').addEventListener('input', e => {
    n.value = Number(e.target.valueAsNumber.toFixed(PARAM_INPUT_DECIMALS));
    previewSplit();
  });
  n.addEventListener('input', previewSplit);
  $('settings-form').addEventListener('submit', async e => {
    e.preventDefault();
    if (state.savingSettings || ![n, slip, vol, fill, seed, $('global-liquidity-period'), $('global-liquidity-timeframe'), $('global-optuna-startup-trials'), ...$('search-start-parameters').querySelectorAll('input')].every(x => x.reportValidity())) return;
    for (const group of $('search-start-parameters').children) {
      const entry = group.querySelector('input[data-parameter="entry_z"][data-role="start"]');
      const exit = group.querySelector('input[data-parameter="exit_z"][data-role="start"]');
      if (entry && exit && Math.abs(exit.valueAsNumber) >= entry.valueAsNumber) {
        $('settings-error').textContent = 'Порог выхода должен быть меньше порога входа по модулю.';
        return;
      }
      const windowInput = group.querySelector('input[data-parameter="lookback"],input[data-parameter="window"]');
      if (entry && exit && windowInput) {
        for (const role of ['start', 'low', 'high']) {
          const value = group.querySelector(`input[data-parameter="${windowInput.dataset.parameter}"][data-role="${role}"]`);
          if (value?.valueAsNumber === 1) {
            $('settings-error').textContent = `${windowInput.dataset.parameter}: используйте 0 или не менее 2 наблюдений.`;
            return;
          }
        }
      }
    }
    for (const input of $('search-start-parameters').querySelectorAll('input[data-role="start"]')) {
      const group = input.closest('fieldset');
      const low = group.querySelector(`input[data-parameter="${input.dataset.parameter}"][data-role="low"]`).valueAsNumber;
      const high = group.querySelector(`input[data-parameter="${input.dataset.parameter}"][data-role="high"]`).valueAsNumber;
      if (low > high || input.valueAsNumber < low || input.valueAsNumber > high) {
        $('settings-error').textContent = `${input.dataset.parameter}: требуется low ≤ начальная точка ≤ high.`;
        return;
      }
    }
    const payload = {
      validation_percent: n.valueAsNumber,
      slippage_ticks: slip.valueAsNumber,
      entry_volume_cap_percent: vol.valueAsNumber,
      initial_capital_rub: state.preferences.initial_capital_rub,
      liquidity_period: $('global-liquidity-period').value,
      liquidity_timeframe: $('global-liquidity-timeframe').value,
      timeframe: state.selectedTimeframe,
      price_fill: fill.value,
      random_seed: seed.valueAsNumber,
      optuna_trials: state.preferences.optuna_trials,
      optuna_startup_trials: $('global-optuna-startup-trials').valueAsNumber,
      search_parameter_bounds: [...$('search-start-parameters').querySelectorAll('input[data-role="low"],input[data-role="high"]')].reduce((all, input) => {
        (((all[input.dataset.strategy] ||= {})[input.dataset.parameter]) ||= {})[input.dataset.role] = input.valueAsNumber;
        return all;
      }, {}),
      search_start_parameters: [...$('search-start-parameters').querySelectorAll('input[data-role="start"]')].reduce((all, input) => {
        (all[input.dataset.strategy] ||= {})[input.dataset.parameter] = input.valueAsNumber;
        return all;
      }, {}),
      margin_method: $('global-margin-method').value,
    };
    expandFamilySearchSettings(payload, searchSettingFamilies());
    if (!preferencesDiffer(payload)) {
      // Nothing to save or recompute: keep the current result on screen.
      $('settings-error').textContent = '';
      dlg.close();
      return;
    }
    generations.settings.next();
    state.savingSettings = true;
    submit.disabled = $('cancel-settings').disabled = true;
    $('settings-error').textContent = '';
    cancelSearch();
    emit(EVENTS.INVALIDATE);
    let saved = false;
    try {
      const x = await api('/api/settings', payload);
      setPreferences(x);
      dlg.close();
      saved = true;
      try {
        localStorage.setItem(SETTINGS_EVENT_KEY, JSON.stringify([Date.now(), allSettingsKey(state.preferences)]));
      } catch (_) {}
    } catch (err) {
      $('settings-error').textContent = err.message;
    } finally {
      submit.disabled = $('cancel-settings').disabled = false;
      state.savingSettings = false;
    }
    if (saved && state.catalog) {
      try {
        const hasAvailable = await refreshCatalog();
        if (hasAvailable) void runShow();
      } catch (err) {
        console.error(err);
      }
    }
  });
  window.addEventListener('storage', e => {
    if (e.key === SETTINGS_EVENT_KEY) void refreshGlobalSettings();
  });
  on(EVENTS.SWITCH_TIMEFRAME, async e => {
    await persistPreferences({ timeframe: e.detail || '1d' }, runShow);
  });
  on(EVENTS.SWITCH_OPTUNA_TRIALS, async e => {
    await persistPreferences({ optuna_trials: Number(e.detail) || DEFAULT_OPTUNA_TRIALS }, runShow);
  });
  document.addEventListener('visibilitychange', () => {
    if (state.catalog && !document.hidden) void refreshGlobalSettings();
  });
}

/* Persist a change of the header controls and refresh what depends on it. */
async function persistPreferences(patch, runShow) {
  if (state.savingSettings) return;
  state.savingSettings = true;
  const controls = [$('global-capital'), $('global-optuna-trials'), ...$('global-timeframe').querySelectorAll('button')];
  controls.forEach(control => { control.disabled = true; });
  try {
    const x = await api('/api/settings', { ...state.preferences, ...patch });
    setPreferences(x);
    try {
      localStorage.setItem(SETTINGS_EVENT_KEY, JSON.stringify([Date.now(), allSettingsKey(state.preferences)]));
    } catch (_) {}
    if (state.catalog) {
      const hasAvailable = await refreshCatalog();
      if (hasAvailable) void runShow();
    }
  } catch (err) {
    setPreferences(state.preferences);
    status(err.message);
  } finally {
    controls.forEach(control => { control.disabled = false; });
    state.savingSettings = false;
  }
}
