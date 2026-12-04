import {
  AXIS_DECIMALS_FRACTIONAL,
  AXIS_DECIMALS_INTEGRAL,
  GROUP_PROFILE_DELAY_MS,
  PROGRESS_PLATEAU_IDLE_TAU_MS,
  PROGRESS_PLATEAU_PREPARE_CEIL_PCT,
  PROGRESS_PLATEAU_PREPARE_FLOOR_PCT,
  PROGRESS_PLATEAU_PREPARE_TAU_MS,
  PROGRESS_PLATEAU_SCORE_CEIL_PCT,
  PROGRESS_PLATEAU_STAGE_CEIL_PCT,
  PROGRESS_PLATEAU_STAGE_TAU_MS,
  TIP_CURSOR_OFFSET_Y_PX,
  TIP_EDGE_MARGIN_PX,
  TIP_EDGE_MARGIN_Y_PX,
} from './constants.js';
import { $, apiStream, el, emit, finishProgress, fmt, signed, startProgress, updateProgressChannel } from './dom.js';
import { settingsKey, state } from './state.js';
import { activeInputs, groupSpec, pointError, sharedInputs, sharedRequest } from './strategy-plans.js';

export function hidePlateauTip() {
  if (state.openLamp) {
    state.openLamp.removeAttribute('aria-describedby');
    state.openLamp = null;
  }
  $('plateau-tip').hidden = true;
}

/* The tooltip body is a list of rows so that the current value can be marked
 * with its own colour inside the neighbours list. A row is either plain text
 * or the highlighted current value. */
function tipRows(lamp) {
  const raw = lamp.dataset.rows;
  if (!raw) return [{ text: lamp.dataset.detail || 'Нет оценки.' }];
  try {
    const rows = JSON.parse(raw);
    return Array.isArray(rows) && rows.length ? rows : [{ text: lamp.dataset.detail || 'Нет оценки.' }];
  } catch (_) {
    return [{ text: lamp.dataset.detail || 'Нет оценки.' }];
  }
}

function showPlateauTip(lamp) {
  hidePlateauTip();
  state.openLamp = lamp;
  const tip = $('plateau-tip');
  const body = document.createDocumentFragment();
  for (const row of tipRows(lamp)) {
    const line = el('div', row.current ? 'tip-row tip-current' : 'tip-row', row.text);
    body.append(line);
  }
  tip.replaceChildren(el('strong', '', lamp.dataset.heading), body);
  tip.hidden = false;
  lamp.setAttribute('aria-describedby', 'plateau-tip');
  const r = lamp.getBoundingClientRect();
  const w = tip.offsetWidth;
  const h = tip.offsetHeight;
  // A tooltip is kept fully on screen: it flips above the lamp when the space below is
  // too small for the text, otherwise it hangs from the lamp's bottom edge.
  const gap = TIP_EDGE_MARGIN_Y_PX + TIP_CURSOR_OFFSET_Y_PX / 2;
  tip.style.left = `${Math.max(
    TIP_EDGE_MARGIN_PX,
    Math.min(innerWidth - w - TIP_EDGE_MARGIN_PX, r.right - w / 2),
  )}px`;
  tip.style.top = `${Math.max(
    TIP_EDGE_MARGIN_PX,
    r.bottom + h + gap > innerHeight ? r.top - h - gap : r.bottom + gap,
  )}px`;
}

function drawLamps(inputs, plateau, empty, group) {
  for (const input of inputs) {
    const field = !input.closest('.hidden') ? plateau?.fields?.[input.dataset.axis] : null;
    const lamp = input.nextElementSibling;
    const score = field?.score;
    const level = score == null ? 'unknown' : score >= plateau.green ? 'green' : score >= plateau.amber ? 'amber' : 'red';
    const verdict = { green: 'устойчиво', amber: 'на краю плато', red: 'неустойчиво', unknown: 'нет оценки' }[level];
    lamp.dataset.level = level;
    lamp.dataset.score = score ?? '';
    lamp.dataset.heading = `${input.labels[0].textContent} · ${score == null ? 'нет оценки' : fmt(score, 2) + ' / 100 · ' + verdict}`;
    /* Review gen.1: the tooltip keeps only what the reader needs to act on the
     * traffic light. The train/test period block and the same-bar reference
     * hint are gone, the neighbours heading is gone, and the current value
     * became the highlighted first row of the neighbours list. */
    const rows = group
      ? [
          { text: `Отмеченные окна: ${group.count} · равные веса.` },
        ]
      : [];
    if (field) {
      const fmtAxis = v => fmt(v, Number.isInteger(v) ? AXIS_DECIMALS_INTEGRAL : AXIS_DECIMALS_FRACTIONAL);
      const reportReason = !group ? state.payload?.evaluation?.result?.reason : null;
      if (reportReason) rows.push({ text: reportReason });
      if (field.reason && field.reason !== reportReason) rows.push({ text: `На обучении: ${field.reason}` });
      if (field.center?.utility != null) {
        rows.push({
          text: `${group ? 'Среднее в центре' : 'Центр на обучении'}: ${signed(field.center.utility)} п.п./год сверх LQDT.`,
        });
      }
      const currentUtility = field.center?.utility;
      rows.push({
        text: `Текущее значение: ${fmtAxis(field.value)}${currentUtility == null ? '' : ' → ' + signed(currentUtility) + ' п.п./год'}`,
        current: true,
      });
      for (const n of field.neighbors) {
        rows.push({
          text: `${fmtAxis(n.value)} → ${n.utility == null ? 'нет оценки: ' + n.reason : signed(n.utility) + ' п.п./год'}`,
        });
      }
      if (!field.reason && score != null) rows.push({ text: 'Балл — доля результата центра, сохранённая худшим соседом (0–100).' });
    } else {
      rows.push({ text: empty });
    }
    lamp.dataset.rows = JSON.stringify(rows);
    lamp.dataset.detail = rows.map(r => r.text).join('\n');
    lamp.setAttribute('aria-label', lamp.dataset.heading);
    if (lamp === state.openLamp) showPlateauTip(lamp);
  }
}

export function paintPlateaus(plateau = null, empty = 'Нет оценки для текущего значения.') {
  if (!state.checked.size) drawLamps(activeInputs(), plateau, empty, null);
}

export function bindLamp(input) {
  const shell = input.parentElement;
  const lamp = input.nextElementSibling;
  const open = () => showPlateauTip(lamp);
  shell.addEventListener('pointerenter', open);
  shell.addEventListener('pointerleave', hidePlateauTip);
  shell.addEventListener('focusin', open);
  shell.addEventListener('focusout', hidePlateauTip);
  lamp.addEventListener('click', open);
}

function setGroupState(st, message) {
  const n = $('group-profile-state');
  n.dataset.state = st;
  n.textContent = message;
  if (message) n.title = message;
  else n.removeAttribute('title');
  n.setAttribute('aria-busy', String(st === 'loading'));
}

function paintGroupLamps(plateau, message, st) {
  if (!state.sharedStrategy || !state.checked.size) return;
  setGroupState(st, message);
  drawLamps(sharedInputs(), plateau, message, {
    count: state.checked.size,
    percent: state.preferences.validation_percent,
    reference: sharedRequest().fill === 'reference_same_bar',
  });
}

export function showGroupReading(plateau) {
  const fields = Object.values(plateau.fields);
  const any = fields.some(f => f.score != null);
  const reason = fields.find(f => f.reason)?.reason;
  paintGroupLamps(
    plateau,
    any ? 'Светофор: по средней доходности на обучении.' : `Нет групповой оценки. ${reason || ''}`,
    any ? 'ready' : 'unavailable',
  );
}

export function stopProfile() {
  clearTimeout(state.profileTimer);
  state.profileTimer = null;
  state.profileVersion++;
  state.profileController?.abort();
  state.profileController = null;
  state.profileKey = '';
  finishProgress('plateau');
}

export function refreshGroupProfile(delay = GROUP_PROFILE_DELAY_MS) {
  if (!state.sharedStrategy || !state.checked.size) return;
  const { body, key } = groupSpec();
  if (state.profileKey === key) return;
  stopProfile();
  state.profileKey = key;
  const version = state.profileVersion;
  const error = pointError(sharedInputs());
  if (error) {
    paintGroupLamps(null, error, 'invalid');
    return;
  }
  paintGroupLamps(null, 'Светофор группы: подготовка 0%…', 'loading');
  state.profileTimer = setTimeout(async () => {
    const controller = new AbortController();
    state.profileController = controller;
    startProgress(
      'plateau',
      'Светофор группы: подготовка…',
      PROGRESS_PLATEAU_PREPARE_FLOOR_PCT,
      PROGRESS_PLATEAU_PREPARE_CEIL_PCT,
      PROGRESS_PLATEAU_PREPARE_TAU_MS,
    );
    try {
      const r = await apiStream('/api/proof/plateau', { ...body, dataset_epoch: state.datasetEpoch }, controller.signal, ev => {
        if (version !== state.profileVersion) return;
        const pctVal = Math.round(ev.percent || 0);
        updateProgressChannel(
          'plateau',
          ev.percent || 0,
          ev.label || 'Светофор группы…',
          ev.stage === 'prepare' ? PROGRESS_PLATEAU_STAGE_CEIL_PCT : PROGRESS_PLATEAU_SCORE_CEIL_PCT,
          ev.stage === 'plateau' ? PROGRESS_PLATEAU_STAGE_TAU_MS : PROGRESS_PLATEAU_IDLE_TAU_MS,
        );
        setGroupState('loading', `${ev.label || 'Светофор группы…'} (${pctVal}%)`);
      });
      if (version !== state.profileVersion) return;
      if (settingsKey(r) !== settingsKey()) {
        emit('moex:stale-settings');
        return;
      }
      if (r.plateau) {
        showGroupReading(r.plateau);
      } else {
        const xs = r.excluded || [];
        const first = xs[0];
        paintGroupLamps(
          null,
          `Нет групповой оценки: не прошли проверку ${xs.length} из ${r.member_count}. ${first ? first.target.pair + ' — ' + first.reason : ''} Отметки сохранены.`,
          'unavailable',
        );
      }
    } catch (e) {
      if (version === state.profileVersion) {
        state.profileKey = '';
        paintGroupLamps(null, 'Не удалось рассчитать светофор группы: ' + e.message, 'unavailable');
      }
    } finally {
      if (version === state.profileVersion) {
        state.profileController = null;
        finishProgress('plateau');
      }
    }
  }, delay);
}
