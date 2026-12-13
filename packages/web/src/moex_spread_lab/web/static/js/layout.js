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
import { $ } from './dom.js';
import { bindPointerDrag } from './pointer-drag.js';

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
let desiredSelectionSplit = SELECTION_SPLIT_INITIAL_PCT;
let selectionSplit = SELECTION_SPLIT_INITIAL_PCT;
const clamp = (value, min, max) => Math.max(min, Math.min(max, value));

function selectionSplitBounds() {
  const container = $('selection-lists');
  const handle = $('resize-selection-lists');
  if (!container) return { min: SELECTION_SPLIT_MIN_PCT, max: SELECTION_SPLIT_MAX_PCT };
  const available = container.clientHeight - (handle ? handle.offsetHeight : SPLIT_HANDLE_FALLBACK_PX);
  if (available <= MIN_PICK_PANEL_HEIGHT_PX * 2) {
    return { min: SELECTION_SPLIT_INITIAL_PCT, max: SELECTION_SPLIT_INITIAL_PCT };
  }
  const min = Math.max(SELECTION_SPLIT_MIN_PCT, (MIN_PICK_PANEL_HEIGHT_PX / available) * PERCENT_BASE);
  const max = Math.min(SELECTION_SPLIT_MAX_PCT, PERCENT_BASE - (MIN_PICK_PANEL_HEIGHT_PX / available) * PERCENT_BASE);
  return { min, max: Math.max(min, max) };
}

function applySelectionSplit(value, remember = true) {
  const requested = clamp(Number(value), SELECTION_SPLIT_MIN_PCT, SELECTION_SPLIT_MAX_PCT);
  if (remember) desiredSelectionSplit = requested;
  const { min, max } = selectionSplitBounds();
  const percent = clamp(requested, min, max);
  selectionSplit = percent;
  const container = $('selection-lists');
  if (container) {
    container.style.setProperty('--selection-top', `${percent.toFixed(2)}fr`);
    container.style.setProperty('--selection-bottom', `${(PERCENT_BASE - percent).toFixed(2)}fr`);
  }
  const handle = $('resize-selection-lists');
  if (handle) {
    const rounded = Math.round(percent);
    handle.setAttribute('aria-valuemin', String(Math.round(min)));
    handle.setAttribute('aria-valuemax', String(Math.round(max)));
    handle.setAttribute('aria-valuenow', String(rounded));
    handle.setAttribute('aria-valuetext', `${rounded}% верхний список`);
  }
}

function applyColumnWidth(name, value, remember = true) {
  const column = RESIZABLE_COLUMNS.find(candidate => candidate.key === name);
  if (!column) return;
  const requested = clamp(Math.round(value), column.min, column.max);
  if (remember) desiredColumnWidths[name] = requested;
  const other = columnWidths[column.key === 'selection' ? 'norm' : 'selection'];
  const maximum =
    window.innerWidth <= LAYOUT_NARROW_VIEWPORT_PX
      ? column.max
      : clamp($('layout').clientWidth - LAYOUT_OTHER_COLUMNS_RESERVE_PX - other, column.min, column.max);
  const width = clamp(requested, column.min, maximum);
  columnWidths[name] = width;
  $('layout').style.setProperty(column.cssVar, `${width}px`);
  const handle = $(column.handleId);
  if (handle) {
    handle.setAttribute('aria-valuemin', String(column.min));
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

function persistLayout() {
  try {
    localStorage.setItem(
      LAYOUT_STORAGE_KEY,
      JSON.stringify({
        ...desiredColumnWidths,
        selectionSplit: Math.round(desiredSelectionSplit * SPLIT_PERSIST_PRECISION) / SPLIT_PERSIST_PRECISION,
      }),
    );
  } catch (_) {
    // Layout persistence is best-effort when browser storage is unavailable or full.
  }
}

function restoreLayout() {
  let saved = {};
  try {
    saved = JSON.parse(localStorage.getItem(LAYOUT_STORAGE_KEY) || '{}') || {};
  } catch (_) {
    // Corrupt or unavailable storage leaves the built-in layout as the safe default.
  }
  for (const column of RESIZABLE_COLUMNS) {
    const width = Number(saved[column.key]);
    columnWidths[column.key] = desiredColumnWidths[column.key] = clamp(
      Math.round(Number.isFinite(width) && saved[column.key] != null ? width : column.initial),
      column.min,
      column.max,
    );
  }
  const savedSplit = Number(saved.selectionSplit);
  selectionSplit = desiredSelectionSplit = clamp(
    Number.isFinite(savedSplit) && saved.selectionSplit != null ? savedSplit : SELECTION_SPLIT_INITIAL_PCT,
    SELECTION_SPLIT_MIN_PCT,
    SELECTION_SPLIT_MAX_PCT,
  );
  applyResponsiveWidths();
}

function bindColumnResize(column) {
  const handle = $(column.handleId);
  if (!handle) return;
  bindPointerDrag(handle, {
    axis: 'x',
    start: () => {
      const startWidth = columnWidths[column.key];
      handle.classList.add('active');
      document.body.classList.add('is-resizing');
      return { startWidth };
    },
    move: (event, delta, { startWidth }) => applyColumnWidth(column.key, startWidth + delta),
    finish: () => {
      handle.classList.remove('active');
      document.body.classList.remove('is-resizing');
      persistLayout();
    },
  });
  handle.addEventListener('keydown', event => {
    const next =
      event.key === 'ArrowLeft' || event.key === 'ArrowRight'
        ? columnWidths[column.key] +
          (event.key === 'ArrowRight' ? 1 : -1) *
            (event.shiftKey ? COLUMN_RESIZE_COARSE_STEP_PX : COLUMN_RESIZE_STEP_PX)
        : event.key === 'Home'
          ? column.min
          : event.key === 'End'
            ? column.max
            : null;
    if (next == null) return;
    event.preventDefault();
    applyColumnWidth(column.key, next);
    persistLayout();
  });
}

function bindSelectionSplitResize(handle) {
  bindPointerDrag(handle, {
    axis: 'y',
    start: () => {
      const container = $('selection-lists');
      const topPanel = container?.firstElementChild;
      if (!container || !topPanel) return false;
      const available = container.clientHeight - handle.offsetHeight;
      if (available <= 0) return false;
      const startTopHeight = topPanel.getBoundingClientRect().height;
      handle.classList.add('active');
      document.body.classList.add('is-resizing-row');
      return { available, startTopHeight };
    },
    move: (event, delta, { available, startTopHeight }) => {
      const percent = ((startTopHeight + delta) / available) * PERCENT_BASE;
      applySelectionSplit(percent);
    },
    finish: () => {
      handle.classList.remove('active');
      document.body.classList.remove('is-resizing-row');
      persistLayout();
    },
  });
  handle.addEventListener('dblclick', () => {
    applySelectionSplit(SELECTION_SPLIT_INITIAL_PCT);
    persistLayout();
  });
  handle.addEventListener('keydown', event => {
    const next =
      event.key === 'ArrowUp' || event.key === 'ArrowDown'
        ? selectionSplit +
          (event.key === 'ArrowDown' ? 1 : -1) *
            (event.shiftKey ? SPLIT_RESIZE_COARSE_STEP_PCT : SPLIT_RESIZE_STEP_PCT)
        : event.key === 'Home'
          ? SELECTION_SPLIT_MIN_PCT
          : event.key === 'End'
            ? SELECTION_SPLIT_MAX_PCT
            : null;
    if (next == null) return;
    event.preventDefault();
    applySelectionSplit(next);
    persistLayout();
  });
}

export function initLayoutResizers() {
  restoreLayout();
  RESIZABLE_COLUMNS.forEach(bindColumnResize);
  const splitHandle = $('resize-selection-lists');
  if (splitHandle) bindSelectionSplitResize(splitHandle);
  window.addEventListener('resize', applyResponsiveWidths);
}
