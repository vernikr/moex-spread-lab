import {
  COPY_FEEDBACK_MS,
  MS_PER_SECOND,
  PERCENT_BASE,
  PROGRESS_INDETERMINATE_OPACITY,
  PROGRESS_PERCENT_MAX,
  PROGRESS_PERCENT_MIN,
  PROGRESS_TICK_FAST_MS,
  PROGRESS_TICK_IDLE_MS,
} from './constants.js';
import { $ } from './dom.js';

const PROGRESS_PRIORITY = ['search', 'chart', 'plateau', 'windows', 'boot'];
const progressChannels = new Map();
let progressTicker = null;
let progressHideTimer = null;

function renderProgressUi() {
  const channel = PROGRESS_PRIORITY.map(key => progressChannels.get(key)).find(Boolean);
  const barWrap = $('render-progress');
  const bar = $('render-progress-bar');
  const pill = $('progress-pill');
  if (!channel) {
    clearInterval(progressTicker);
    progressTicker = null;
    if (!progressHideTimer) {
      barWrap.classList.remove('active');
      barWrap.setAttribute('aria-hidden', 'true');
      bar.style.width = '0%';
      barWrap.setAttribute('aria-valuenow', '0');
      barWrap.setAttribute('aria-valuetext', 'Ожидание');
      pill.hidden = true;
      pill.textContent = '';
    }
    return;
  }
  clearTimeout(progressHideTimer);
  progressHideTimer = null;
  if (channel.ceiling > channel.floor && channel.tauMs) {
    const ease = 1 - Math.exp(-Math.max(0, performance.now() - channel.startedAt) / channel.tauMs);
    channel.visual = Math.min(channel.ceiling, Math.max(channel.visual, channel.floor + (channel.ceiling - channel.floor) * ease));
  } else {
    channel.visual = channel.floor;
  }
  const percent = Math.max(PROGRESS_PERCENT_MIN, Math.min(PROGRESS_PERCENT_MAX, Math.round(channel.visual)));
  const elapsed = Math.floor((performance.now() - channel.startedAt) / MS_PER_SECOND);
  const text = channel.indeterminate
    ? `${channel.label}${elapsed ? ` · ${elapsed} с` : ''}`
    : channel.label ? `${channel.label} · ${percent}%` : `${percent}%`;
  barWrap.classList.add('active');
  barWrap.setAttribute('aria-hidden', 'false');
  if (channel.indeterminate) barWrap.removeAttribute('aria-valuenow');
  else barWrap.setAttribute('aria-valuenow', String(percent));
  barWrap.setAttribute('aria-valuetext', text);
  bar.style.width = channel.indeterminate ? PERCENT_BASE + '%' : percent + '%';
  bar.style.opacity = channel.indeterminate ? String(PROGRESS_INDETERMINATE_OPACITY) : '1';
  pill.hidden = false;
  pill.textContent = text;
}

export function startProgress(channel, label, floor = 2, ceiling = floor, tauMs = 0) {
  const upperBound = Math.max(floor, ceiling);
  progressChannels.set(channel, { label, floor, ceiling: upperBound, tauMs, startedAt: performance.now(), visual: floor });
  if (upperBound > floor && tauMs > 0 && !progressTicker) progressTicker = setInterval(renderProgressUi, PROGRESS_TICK_FAST_MS);
  renderProgressUi();
}

export function startWaiting(channel, label) {
  const previous = progressChannels.get(channel);
  progressChannels.set(channel, {
    label, floor: 0, ceiling: 0, visual: 0, indeterminate: true,
    startedAt: previous?.indeterminate ? previous.startedAt : performance.now(),
  });
  if (!progressTicker) progressTicker = setInterval(renderProgressUi, PROGRESS_TICK_IDLE_MS);
  renderProgressUi();
}

export function updateProgressChannel(channel, percent, label = '', ceiling = null, tauMs = 0) {
  const previous = progressChannels.get(channel);
  const floor = previous ? Math.max(previous.floor, previous.visual, percent) : percent;
  startProgress(channel, label || previous?.label || '', floor, ceiling ?? floor, tauMs);
}

export function finishProgress(channel) {
  if (!progressChannels.delete(channel)) return;
  if (progressChannels.size) {
    renderProgressUi();
    return;
  }
  const barWrap = $('render-progress');
  barWrap.classList.add('active');
  barWrap.setAttribute('aria-valuenow', String(PROGRESS_PERCENT_MAX));
  $('render-progress-bar').style.width = PERCENT_BASE + '%';
  clearTimeout(progressHideTimer);
  progressHideTimer = setTimeout(() => {
    progressHideTimer = null;
    renderProgressUi();
  }, COPY_FEEDBACK_MS);
}
