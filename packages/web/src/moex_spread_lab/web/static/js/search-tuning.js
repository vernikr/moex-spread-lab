import {
  PROGRESS_PERCENT_MIN,
  PROGRESS_PLATEAU_IDLE_TAU_MS,
  PROGRESS_SEARCH_CEIL_PCT,
  PROGRESS_SEARCH_FINAL_PCT,
  PROGRESS_SEARCH_MAX_STREAM_PCT,
  PROGRESS_SEARCH_PREPARE_CEIL_PCT,
  PROGRESS_SEARCH_PREPARE_FLOOR_PCT,
  PROGRESS_SEARCH_PREPARE_HOLD_PCT,
  PROGRESS_SEARCH_PREPARE_TAU_MS,
  PROGRESS_SEARCH_REPEAT_CEIL_PCT,
  PROGRESS_SEARCH_REPEAT_TAU_MS,
  PROGRESS_SEARCH_START_PCT,
  PROGRESS_SEARCH_STEP_PCT,
} from './constants.js';
import { $, el, status } from './dom.js';
import { apiStream } from './http.js';
import { finishProgress, startProgress, updateProgressChannel } from './progress.js';
import { fmt, pp, signed } from './format.js';
import { EVENTS, emit } from './events.js';
import { generations } from './generation.js';
import { refreshChecks } from './picker.js';
import { paintPlateaus, refreshGroupProfile, showGroupReading, stopProfile } from './plateau-lamps.js';
import { refreshGlobalSettings } from './settings-modal.js';
import { paramLabel, state, strategyLabel, targetKey } from './state.js';
import { executionSettingsKey } from './settings-identity.js';
import { applyToForm, fillCalendarStrategies, fillStrategy, renderSharedEditor, syncEditorScope } from './strategy-form.js';
import {
  activeStrategyName,
  cancelSearch,
  clearGroup,
  currentRequest,
  formKey,
  groupSpec,
  sharedInputs,
  sharedRequest,
  tuneButton,
  tuneState,
} from './strategy-plans.js';
import { rememberGroupWindows } from './window-memory.js';
import { paintWindowReadings, stopWindowReadings } from './window-table.js';

function adoptSearchProfile(result) {
  if (!state.sharedStrategy || !result.selected_parameters) return;
  if (result.selected_strategy && result.selected_strategy !== state.sharedStrategy) {
    state.sharedDrafts.set(state.sharedStrategy, sharedRequest());
    renderSharedEditor({
      strategy: result.selected_strategy,
      parameters: result.selected_parameters,
      fill: result.selected_fill,
    });
  } else {
    for (const n of sharedInputs()) {
      if (n.dataset.axis in result.selected_parameters) n.value = result.selected_parameters[n.dataset.axis];
    }
  }
  stopProfile();
  if (result.plateau && executionSettingsKey(result.group) === executionSettingsKey(state.preferences)) {
    state.profileKey = groupSpec().key;
    showGroupReading(result.plateau);
  } else {
    refreshGroupProfile(0);
  }
}

function displayGroup(result) {
  const g = result.group;
  if (!g) return;
  const root = $('batch-result');
  root.hidden = false;
  root.replaceChildren(
    el(
      'summary',
      '',
      `Последний подбор${result.selected_strategy ? ' · ' + strategyLabel(result.selected_strategy) : ''}${g.execution_reference ? ' · справочно' : ''} · окон: ${g.member_count} · ${g.result_basis === 'validation' ? 'проверка' : 'обучение'}: ${pp(g.result_mean_pp)}`,
    ),
  );
  if (g.execution_reference) {
    root.append(
      el(
        'div',
        'result-warning',
        'Справочный same-bar подбор: закрытие сигнального бара уже известно. Все оценки группы — ориентир, не проверка исполнимой доходности.',
      ),
    );
  }
  root.append(
    el(
      'div',
      'group-note',
      `Среднее на обучении: ${pp(g.training_mean_pp)}. Вес каждого окна одинаков. Это независимые расчёты, не доходность портфеля. График относится к открытому окну; при отметках светофор относится ко всей группе. Годовые ставки пересчитаны по фактическим датам, в том числе для неполного года.`,
    ),
  );
  if (result.strategy_search) {
    root.append(
      el(
        'div',
        'group-note',
        result.strategy_search.alternatives
          .map(a => `${strategyLabel(a.strategy)}: ${a.trial_count} испытаний · ${a.training_best_pp == null ? 'нет допустимого результата' : pp(a.training_best_pp)}`)
          .join(' · '),
      ),
    );
  }
  if (result.selected_parameters) {
    root.append(
      el(
        'div',
        'group-note',
        'Общие параметры · ' +
          Object.entries(result.selected_parameters)
            .map(([k, v]) => `${paramLabel(result.selected_strategy, k)}: ${fmt(v, Number.isInteger(v) ? 0 : 1)}`)
            .join(' · '),
      ),
    );
  }
  const table = el('table');
  const thead = el('thead');
  const headRow = el('tr');
  for (const label of ['Окно', 'Обучение, п.п./год', 'Результат, п.п./год', 'Расчётный период']) headRow.append(el('th', '', label));
  thead.append(headRow);
  table.append(thead);
  for (const r of g.members) {
    const tr = el('tr');
    const e = r.evaluation;
    const range = e?.periods?.[e.result_basis];
    for (const text of [
      (r.target.universe === 'calendar_native' ? 'Календарь · ' : 'Пара · ') + r.target.pair,
      r.training_annualized_excess_pp == null ? '—' : signed(r.training_annualized_excess_pp),
      e?.result.annualized_excess_pp == null ? '—' : signed(e.result.annualized_excess_pp),
      range ? range.join(' — ') + (e.result.calendar_days ? ' · ' + e.result.calendar_days + ' кал. дн.' : '') : '—',
    ]) {
      tr.append(el('td', '', text));
    }
    table.append(tr);
  }
  root.append(table);
  if (result.plateau) {
    root.append(
      el(
        'div',
        'group-note',
        'Устойчивость на обучении: ' +
          Object.entries(result.plateau.fields)
            .map(([k, v]) => `${paramLabel(result.selected_strategy, k)}: ${v.score == null ? 'нет оценки' : fmt(v.score, 0) + '/100'}`)
            .join(' · ') +
          '. Не влияет на выбор максимума.',
      ),
    );
  }
}

function reviewExclusions(result) {
  $('compatibility-list').replaceChildren(...result.excluded.map(x => el('li', '', `${x.target.pair} — ${x.reason}`)));
  $('compatibility-message').textContent =
    (result.strategy_search
      ? `Ни одна из сравниваемых стратегий не может учесть ${result.excluded.length} из ${state.checked.size} отмеченных окон. `
      : `Для стратегии «${strategyLabel(state.sharedStrategy || activeStrategyName())}» при этих условиях исполнения не подходят ${result.excluded.length} из ${state.checked.size} отмеченных окон. `) +
    (result.remaining_count ? `После снятия отметок в подборе останется ${result.remaining_count}.` : 'Совместимых окон не останется. Подбор не запустится.');
  $('compatibility-yes').textContent = result.remaining_count ? 'Снять отметки и продолжить' : 'Снять отметки';
  $('compatibility').showModal();
  return new Promise(resolve => {
    state.resolveCompatibility = resolve;
  });
}

async function startTuning(runShow) {
  const explicit = state.checked.size > 0;
  if ((!explicit && !state.leaves.get(state.leafId)?.enabled) || state.tuning) return;
  const request = { ...(explicit ? sharedRequest() : currentRequest()), optimize_strategy: true, price_fill: state.preferences.price_fill };
  stopWindowReadings();
  if (!explicit) emit(EVENTS.INVALIDATE);
  const id = generations.search.next();
  const fresh = () => generations.search.isCurrent(id);
  const controller = new AbortController();
  state.searchController = controller;
  state.searchUsesChecks = explicit;
  state.tuning = true;
  tuneState('');
  tuneButton(true, PROGRESS_SEARCH_START_PCT);
  startProgress(
    'search',
    'Подготовка к подбору…',
    PROGRESS_SEARCH_PREPARE_FLOOR_PCT,
    PROGRESS_SEARCH_PREPARE_HOLD_PCT,
    PROGRESS_SEARCH_PREPARE_TAU_MS,
  );
  status('');
  clearGroup();
  try {
    let result;
    while (fresh()) {
      const targets = [...state.checked].map(k => state.leaves.get(k).target);
      result = await apiStream('/api/proof/optimize', { ...request, ...(explicit ? { targets } : {}), dataset_epoch: state.datasetEpoch }, controller.signal, ev => {
        if (!fresh()) return;
        const pctVal = Math.max(
          PROGRESS_PERCENT_MIN,
          Math.min(PROGRESS_SEARCH_MAX_STREAM_PCT, Math.round(ev.percent || 0)),
        );
        const ceil =
          ev.stage === 'prepare'
            ? PROGRESS_SEARCH_PREPARE_CEIL_PCT
            : ev.stage === 'search'
              ? Math.min(PROGRESS_SEARCH_CEIL_PCT, ev.percent + PROGRESS_SEARCH_STEP_PCT)
              : PROGRESS_SEARCH_MAX_STREAM_PCT;
        updateProgressChannel(
          'search',
          ev.percent || 0,
          ev.label || 'Поиск…',
          ceil,
          ev.stage === 'prepare' ? PROGRESS_SEARCH_PREPARE_TAU_MS : PROGRESS_PLATEAU_IDLE_TAU_MS,
        );
        tuneButton(true, pctVal);
      });
      if (!fresh()) return;
      if (executionSettingsKey(result.group || result.evaluation || result) !== executionSettingsKey(state.preferences)) {
        cancelSearch();
        void refreshGlobalSettings(true);
        tuneState('Настройки расчёта изменились. Запустите подбор заново.');
        return;
      }
      if (result.status !== 'selection_requires_confirmation') break;
      finishProgress('search');
      const ok = await reviewExclusions(result);
      if (!fresh()) return;
      if (!ok) {
        tuneState('Подбор отменён. Отметки не изменены.');
        return;
      }
      for (const x of result.excluded) state.checked.delete(targetKey(x.target));
      syncEditorScope();
      refreshChecks();
      refreshGroupProfile();
      if (!state.checked.size) {
        await runShow(true);
        if (fresh()) tuneState('Совместимых отмеченных окон нет. Подбор не запускался.');
        return;
      }
      startProgress(
        'search',
        'Повторная подготовка окон…',
        PROGRESS_SEARCH_PREPARE_FLOOR_PCT,
        PROGRESS_SEARCH_REPEAT_CEIL_PCT,
        PROGRESS_SEARCH_REPEAT_TAU_MS,
      );
    }
    if (!fresh()) return;
    if (result.selected_parameters) {
      for (const row of result.group.members) {
        if (!row.selection) continue;
        const k = targetKey(row.target);
        state.formStates.set(formKey(k, row.selection.strategy), row.selection);
        if (k === state.leafId) {
          if (state.universe === 'pair_screen') fillStrategy(row.selection.strategy);
          else fillCalendarStrategies(row.selection.strategy);
          applyToForm(row.selection);
        }
      }
    }
    rememberGroupWindows(result);
    paintWindowReadings();
    adoptSearchProfile(result);
    updateProgressChannel('search', PROGRESS_SEARCH_FINAL_PCT, 'Обновление графика и сводки…');
    await runShow(true);
    if (!fresh()) return;
    displayGroup(result);
    const rejections = (result.rejection_summary || []).map(r => `${r.reason} (${r.trials} испытаний)`).join(' ');
    tuneState(result.selected_parameters ? '' : [result.reason || 'Нет допустимого результата. Параметры сохранены.', rejections, rejections && result.strategy_search?.target_count > 1 ? 'Для группы указано первое препятствие каждого испытания; это не полный перечень проблем всех окон.' : ''].filter(Boolean).join(' '), false);
  } catch (e) {
    if (fresh()) tuneState(`Подбор недоступен: ${e.message}`);
  } finally {
    if (fresh()) {
      state.tuning = false;
      state.searchController = null;
      finishProgress('search');
      tuneButton();
      if (state.payload) paintPlateaus(state.payload.plateau);
    }
  }
}

export function bindSearchButton(runShow) {
  $('auto-tune').addEventListener('click', () => void startTuning(runShow));
}
