import {
  COLUMN_RESIZE_COARSE_STEP_PX,
  COLUMN_RESIZE_STEP_PX,
  LAYOUT_NARROW_VIEWPORT_PX,
  LAYOUT_OTHER_COLUMNS_RESERVE_PX,
  LAYOUT_STORAGE_KEY,
  MIN_PICK_PANEL_HEIGHT_PX,
  NORM_COLUMN_INITIAL_PX,
  NORM_COLUMN_MAX_PX,
  NORM_COLUMN_MIN_PX,
  PERCENT_BASE,
  SELECTION_COLUMN_INITIAL_PX,
  SELECTION_COLUMN_MAX_PX,
  SELECTION_COLUMN_MIN_PX,
  SELECTION_SPLIT_INITIAL_PCT,
  SELECTION_SPLIT_MAX_PCT,
  SELECTION_SPLIT_MIN_PCT,
  SPLIT_HANDLE_FALLBACK_PX,
  SPLIT_PERSIST_PRECISION,
  SPLIT_RESIZE_COARSE_STEP_PCT,
  SPLIT_RESIZE_STEP_PCT,
} from './constants.js';
import { diagnosticCode } from './data-reasons.js';
import { $, GROUP_RU, el } from './dom.js';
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

const COLUMN_LAYOUT_KEY = LAYOUT_STORAGE_KEY;
const RESIZABLE_COLUMNS = [
  {
    key: 'selection',
    cssVar: '--selection-width',
    handleId: 'resize-selection',
    min: SELECTION_COLUMN_MIN_PX,
    max: SELECTION_COLUMN_MAX_PX,
    initial: SELECTION_COLUMN_INITIAL_PX,
  },
  {
    key: 'norm',
    cssVar: '--norm-width',
    handleId: 'resize-norm',
    min: NORM_COLUMN_MIN_PX,
    max: NORM_COLUMN_MAX_PX,
    initial: NORM_COLUMN_INITIAL_PX,
  },
];
const desiredColumnWidths = {
  selection: SELECTION_COLUMN_INITIAL_PX,
  norm: NORM_COLUMN_INITIAL_PX,
};
const columnWidths = { selection: SELECTION_COLUMN_INITIAL_PX, norm: NORM_COLUMN_INITIAL_PX };
const SELECTION_SPLIT_MIN = SELECTION_SPLIT_MIN_PCT;
const SELECTION_SPLIT_MAX = SELECTION_SPLIT_MAX_PCT;
const SELECTION_SPLIT_INITIAL = SELECTION_SPLIT_INITIAL_PCT;
const MIN_PICK_PANEL_HEIGHT = MIN_PICK_PANEL_HEIGHT_PX;
let desiredSelectionSplit = SELECTION_SPLIT_INITIAL;
let selectionSplit = SELECTION_SPLIT_INITIAL;
const clamp = (v, min, max) => Math.max(min, Math.min(max, v));

function selectionSplitBounds() {
  const container = $('selection-lists');
  const handle = $('resize-selection-lists');
  if (!container) return { min: SELECTION_SPLIT_MIN, max: SELECTION_SPLIT_MAX };
  const avail = container.clientHeight - (handle ? handle.offsetHeight : SPLIT_HANDLE_FALLBACK_PX);
  if (avail <= MIN_PICK_PANEL_HEIGHT * 2) return { min: SELECTION_SPLIT_INITIAL, max: SELECTION_SPLIT_INITIAL };
  const minPct = Math.max(SELECTION_SPLIT_MIN, (MIN_PICK_PANEL_HEIGHT / avail) * PERCENT_BASE);
  const maxPct = Math.min(SELECTION_SPLIT_MAX, PERCENT_BASE - (MIN_PICK_PANEL_HEIGHT / avail) * PERCENT_BASE);
  return { min: minPct, max: Math.max(minPct, maxPct) };
}

function applySelectionSplit(value, remember = true) {
  const requested = clamp(Number(value), SELECTION_SPLIT_MIN, SELECTION_SPLIT_MAX);
  if (remember) desiredSelectionSplit = requested;
  const { min, max } = selectionSplitBounds();
  const pct = clamp(requested, min, max);
  selectionSplit = pct;
  const container = $('selection-lists');
  if (container) {
    container.style.setProperty('--selection-top', `${pct.toFixed(2)}fr`);
    container.style.setProperty('--selection-bottom', `${(100 - pct).toFixed(2)}fr`);
  }
  const handle = $('resize-selection-lists');
  if (handle) {
    const rounded = Math.round(pct);
    handle.setAttribute('aria-valuemin', String(Math.round(min)));
    handle.setAttribute('aria-valuemax', String(Math.round(max)));
    handle.setAttribute('aria-valuenow', String(rounded));
    handle.setAttribute('aria-valuetext', `${rounded}% верхний список`);
  }
}

function applyColumnWidth(name, value, remember = true) {
  const col = RESIZABLE_COLUMNS.find(x => x.key === name);
  if (!col) return;
  const requested = clamp(Math.round(value), col.min, col.max);
  if (remember) desiredColumnWidths[name] = requested;
  const other = columnWidths[col.key === 'selection' ? 'norm' : 'selection'];
  const maximum =
    window.innerWidth <= LAYOUT_NARROW_VIEWPORT_PX
      ? col.max
      : clamp($('layout').clientWidth - LAYOUT_OTHER_COLUMNS_RESERVE_PX - other, col.min, col.max);
  const width = clamp(requested, col.min, maximum);
  columnWidths[name] = width;
  $('layout').style.setProperty(col.cssVar, `${width}px`);
  const handle = $(col.handleId);
  if (handle) {
    handle.setAttribute('aria-valuemin', String(col.min));
    handle.setAttribute('aria-valuemax', String(maximum));
    handle.setAttribute('aria-valuenow', String(width));
    handle.setAttribute('aria-valuetext', `${width} пикселей`);
  }
}

function applyResponsiveWidths() {
  applyColumnWidth('norm', desiredColumnWidths.norm, false);
  applyColumnWidth('selection', desiredColumnWidths.selection, false);
  applySelectionSplit(desiredSelectionSplit, false);
}

function persistColumnWidths() {
  try {
    localStorage.setItem(
      COLUMN_LAYOUT_KEY,
      JSON.stringify({
        ...desiredColumnWidths,
        selectionSplit:
          Math.round(desiredSelectionSplit * SPLIT_PERSIST_PRECISION) / SPLIT_PERSIST_PRECISION,
      }),
    );
  } catch (_) {}
}

export function initColumnResizers() {
  let saved = {};
  try {
    saved = JSON.parse(localStorage.getItem(COLUMN_LAYOUT_KEY) || '{}') || {};
  } catch (_) {}
  for (const col of RESIZABLE_COLUMNS) {
    const w = Number(saved[col.key]);
    columnWidths[col.key] = desiredColumnWidths[col.key] = clamp(
      Math.round(Number.isFinite(w) && saved[col.key] != null ? w : col.initial),
      col.min,
      col.max,
    );
  }
  const savedSplit = Number(saved.selectionSplit);
  selectionSplit = desiredSelectionSplit = clamp(
    Number.isFinite(savedSplit) && saved.selectionSplit != null ? savedSplit : SELECTION_SPLIT_INITIAL,
    SELECTION_SPLIT_MIN,
    SELECTION_SPLIT_MAX,
  );
  applyResponsiveWidths();
  for (const col of RESIZABLE_COLUMNS) {
    const handle = $(col.handleId);
    if (!handle) continue;
    handle.addEventListener('pointerdown', event => {
      if (event.button !== 0) return;
      event.preventDefault();
      const { pointerId, clientX: startX } = event;
      const startWidth = columnWidths[col.key];
      handle.classList.add('active');
      document.body.classList.add('is-resizing');
      try {
        handle.setPointerCapture(pointerId);
      } catch (_) {}
      const move = e => {
        if (e.pointerId === pointerId) applyColumnWidth(col.key, startWidth + e.clientX - startX);
      };
      const finish = e => {
        if (e.pointerId !== pointerId) return;
        if (e.type === 'pointerup') move(e);
        for (const t of ['pointermove', 'pointerup', 'pointercancel']) handle.removeEventListener(t, t === 'pointermove' ? move : finish);
        handle.classList.remove('active');
        document.body.classList.remove('is-resizing');
        persistColumnWidths();
        try {
          if (handle.hasPointerCapture(pointerId)) handle.releasePointerCapture(pointerId);
        } catch (_) {}
      };
      handle.addEventListener('pointermove', move);
      handle.addEventListener('pointerup', finish);
      handle.addEventListener('pointercancel', finish);
    });
    handle.addEventListener('keydown', event => {
      const next =
        event.key === 'ArrowLeft' || event.key === 'ArrowRight'
          ? columnWidths[col.key] +
            (event.key === 'ArrowRight' ? 1 : -1) *
              (event.shiftKey ? COLUMN_RESIZE_COARSE_STEP_PX : COLUMN_RESIZE_STEP_PX)
          : event.key === 'Home'
            ? col.min
            : event.key === 'End'
              ? col.max
              : null;
      if (next == null) return;
      event.preventDefault();
      applyColumnWidth(col.key, next);
      persistColumnWidths();
    });
  }
  const rowHandle = $('resize-selection-lists');
  if (rowHandle) {
    rowHandle.addEventListener('pointerdown', event => {
      if (event.button !== 0) return;
      const container = $('selection-lists');
      const topPanel = container?.firstElementChild;
      if (!container || !topPanel) return;
      event.preventDefault();
      const { pointerId, clientY: startY } = event;
      const avail = container.clientHeight - rowHandle.offsetHeight;
      if (avail <= 0) return;
      const startTopHeight = topPanel.getBoundingClientRect().height;
      rowHandle.classList.add('active');
      document.body.classList.add('is-resizing-row');
      try {
        rowHandle.setPointerCapture(pointerId);
      } catch (_) {}
      const move = e => {
        if (e.pointerId !== pointerId) return;
        const pct = ((startTopHeight + e.clientY - startY) / avail) * PERCENT_BASE;
        applySelectionSplit(pct);
      };
      const finish = e => {
        if (e.pointerId !== pointerId) return;
        if (e.type === 'pointerup') move(e);
        for (const t of ['pointermove', 'pointerup', 'pointercancel']) {
          rowHandle.removeEventListener(t, t === 'pointermove' ? move : finish);
        }
        rowHandle.classList.remove('active');
        document.body.classList.remove('is-resizing-row');
        persistColumnWidths();
        try {
          if (rowHandle.hasPointerCapture(pointerId)) rowHandle.releasePointerCapture(pointerId);
        } catch (_) {}
      };
      rowHandle.addEventListener('pointermove', move);
      rowHandle.addEventListener('pointerup', finish);
      rowHandle.addEventListener('pointercancel', finish);
    });
    rowHandle.addEventListener('dblclick', () => {
      applySelectionSplit(SELECTION_SPLIT_INITIAL);
      persistColumnWidths();
    });
    rowHandle.addEventListener('keydown', event => {
      const next =
        event.key === 'ArrowUp' || event.key === 'ArrowDown'
          ? selectionSplit +
            (event.key === 'ArrowDown' ? 1 : -1) *
              (event.shiftKey ? SPLIT_RESIZE_COARSE_STEP_PCT : SPLIT_RESIZE_STEP_PCT)
          : event.key === 'Home'
            ? SELECTION_SPLIT_MIN
            : event.key === 'End'
              ? SELECTION_SPLIT_MAX
              : null;
      if (next == null) return;
      event.preventDefault();
      applySelectionSplit(next);
      persistColumnWidths();
    });
  }
  window.addEventListener('resize', applyResponsiveWidths);
}
