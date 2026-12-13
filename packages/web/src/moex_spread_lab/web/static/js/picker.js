import { diagnosticCode } from './data-reasons.js';
import { $, el } from './dom.js';
import { GROUP_RU } from './format.js';
import { EVENTS, emit } from './events.js';
import { refreshGroupProfile } from './plateau-lamps.js';
import { currentPair, pairHasLocalData, state, targetKey } from './state.js';
import {
  fillCalendarStrategies,
  fillStrategy,
  restoreForm,
  syncChartScope,
  syncEditorScope,
  syncGroupStrategyOptions,
} from './strategy-form.js';
import { activeStrategyName, cancelSearch, clearGroup, mappedStrategy, tuneButton, tuneState } from './strategy-plans.js';
import { recentWindows, renderWindowTable, windowHeading } from './window-table.js';
import { pruneWindowMemory } from './window-memory.js';

const FAMILY_RU = {
  perpetual_quarterly_same_asset: 'вечный/квартальный',
  dated_calendar_same_asset: 'датированный календарь',
};

function addLeaf(b, target, meta, enabled = true) {
  const key = targetKey(target);
  if (diagnosticCode(meta) === 'historical_fx_swap_unsupported') {
    meta = { ...meta, from: meta.from || meta.history_support?.requested_from, to: meta.to || meta.history_support?.requested_till };
  }
  const period = meta.from && meta.to ? `${meta.from} — ${meta.to}` : 'Нет локальной истории';
  const leaf = { key, branch: b.key, target, meta, period, from: meta.from, to: meta.to, observations: meta.observations, enabled };
  state.leaves.set(key, leaf);
  b.children.push(leaf);
}

function setChecks(entries, on) {
  // why: integral checkboxes pass whole branch/family child lists; leaves without
  // local history render no checkbox anywhere, so sweeping them into state.checked
  // would silently select windows no strategy can run (and uncheck them invisibly
  // later, flipping the integral to mixed without a visible change).
  const selectable = entries.filter(l => l.enabled);
  for (const l of selectable) {
    if (on) state.checked.add(l.key);
    else state.checked.delete(l.key);
  }
  cancelSearch();
  clearGroup();
  tuneState('');
  syncEditorScope();
  refreshChecks();
  refreshGroupProfile();
  syncChartScope();
}

function initAll(id, entries) {
  const cb = $(id);
  cb._leaves = entries;
  cb.onchange = () => setChecks(entries(), cb.checked);
}

function pickerRow(text, entries, kind, open) {
  const row = el('div', 'picker-row ' + kind + (kind === 'leaf' && !entries[0].enabled ? ' unavailable' : ''));
  const cb = Object.assign(document.createElement('input'), { type: 'checkbox', className: 'pick-check', _leaves: () => entries });
  cb.setAttribute('aria-label', 'Включить в подбор: ' + text);
  cb.addEventListener('change', () => setChecks(entries, cb.checked));
  const button = Object.assign(el('button', 'pick-name', text), { type: 'button', title: text });
  button.addEventListener('click', open);
  row.addEventListener('click', e => {
    if (e.target === row) open();
  });
  row.append(cb, button);
  return row;
}

export function refreshChecks() {
  for (const cb of document.querySelectorAll('.pick-check')) {
    const list = (cb._leaves?.() || []).filter(l => l.enabled);
    const count = list.reduce((s, l) => s + Number(state.checked.has(l.key)), 0);
    cb.disabled = !list.length;
    cb.checked = !!list.length && count === list.length;
    cb.indeterminate = count > 0 && count < list.length;
    cb.setAttribute('aria-checked', cb.indeterminate ? 'mixed' : String(cb.checked));
  }
  tuneButton(state.tuning);
}

function openLeaf(key, preferred = '', run = true) {
  const leaf = state.leaves.get(key);
  if (!leaf) return;
  state.leafId = key;
  const want = mappedStrategy(preferred || state.windowSnapshots.get(key)?.req.strategy || activeStrategyName());
  if (state.universe === 'pair_screen') fillStrategy(want);
  else fillCalendarStrategies(want);
  const branch = state.branches.get(state.branchId);
  if (branch) branch.lastPair = currentPair();
  restoreForm();
  for (const row of document.querySelectorAll('.picker-row[data-branch],.picker-row[data-leaf]')) {
    const on = row.dataset.branch === state.branchId || row.dataset.leaf === state.leafId;
    row.classList.toggle('current', on);
    row.querySelector('button').setAttribute('aria-current', String(on));
  }
  refreshChecks();
  if (run) emit(EVENTS.SCHEDULE, 0);
}

export function findAvailableBranch(preferredKey = '') {
  if (preferredKey && state.branches.get(preferredKey)?.children.some(l => l.enabled)) return preferredKey;
  return [...state.branches.values()].find(b => b.children.some(l => l.enabled))?.key || state.branches.keys().next().value || null;
}

export function openBranch(key, wanted = '', strategy = '', run = true) {
  const b = state.branches.get(key);
  if (!b) return false;
  state.branchId = key;
  state.universe = b.kind;
  $('pair-controls').classList.toggle('hidden', state.universe !== 'pair_screen');
  $('calendar-controls').classList.toggle('hidden', state.universe !== 'calendar_native');
  $('window-label').textContent = windowHeading();
  renderWindowTable(b, openLeaf, setChecks);
  const sorted = recentWindows(b);
  const selected = sorted.find(l => l.target.pair === (wanted || b.lastPair)) || sorted.find(l => l.enabled) || sorted[0];
  if (!selected) {
    state.leafId = '';
    for (const row of document.querySelectorAll('.picker-row[data-branch],.picker-row[data-leaf]')) {
      const on = row.dataset.branch === state.branchId;
      row.classList.toggle('current', on);
      row.querySelector('button')?.setAttribute('aria-current', String(on));
    }
    refreshChecks();
    emit(EVENTS.UNAVAILABLE, { pair: sorted[0]?.meta || null });
    return false;
  }
  openLeaf(selected.key, strategy, run);
  $('window-list').scrollTop = 0;
  return true;
}

export function buildPicker() {
  state.branches.clear();
  state.leaves.clear();
  syncGroupStrategyOptions();
  const create = (kind, id, family, title, asset = null) => {
    const b = { key: kind + '|' + id, kind, id, family, title, asset, children: [] };
    state.branches.set(b.key, b);
    return b;
  };
  for (const p of state.catalog.pair_screen?.pairs || []) {
    const b = state.branches.get('pair_screen|' + p.near) || create('pair_screen', p.near, FAMILY_RU[p.family] || p.family, p.near);
    addLeaf(b, { universe: 'pair_screen', pair: p.id }, p, pairHasLocalData(p));
  }
  for (const a of state.catalog.assets || []) {
    const b = create(
      'calendar_native',
      a.asset,
      'Календарные спреды',
      `${a.asset} · ${a.name} · ${GROUP_RU[a.group] || a.group}${a.monthly ? ' · месячный' : ''}`,
      a,
    );
    for (const w of [...a.windows].reverse()) addLeaf(b, { universe: 'calendar_native', asset: a.asset, pair: w.pair }, w);
  }
  const top = $('main-asset');
  top.replaceChildren();
  const groups = new Map();
  for (const b of state.branches.values()) {
    if (!groups.has(b.family)) groups.set(b.family, []);
    groups.get(b.family).push(b);
  }
  for (const [family, bs] of groups) {
    top.append(
      pickerRow(family, bs.flatMap(b => b.children), 'family', () =>
        openBranch((bs.find(b => b.children.some(l => l.enabled)) || bs[0]).key),
      ),
    );
    for (const b of bs) {
      const row = pickerRow(b.title, b.children, 'branch', () => openBranch(b.key));
      row.dataset.branch = b.key;
      top.append(row);
    }
  }
  pruneWindowMemory();
  initAll('all-assets', () => [...state.leaves.values()]);
  initAll('all-windows', () => state.branches.get(state.branchId)?.children || []);
}
