export const EVENTS = Object.freeze({
  SCHEDULE: 'moex:schedule',
  INVALIDATE: 'moex:invalidate',
  STALE_SETTINGS: 'moex:stale-settings',
  STALE_EPOCH: 'moex:stale-epoch',
  UNAVAILABLE: 'moex:unavailable',
  HOW_TO_LOAD: 'moex:how-to-load',
  SWITCH_TIMEFRAME: 'moex:switch-timeframe',
  SWITCH_OPTUNA_TRIALS: 'moex:switch-optuna-trials',
});

export function emit(type, detail) {
  document.dispatchEvent(new CustomEvent(type, { detail }));
}

export function on(type, listener) {
  document.addEventListener(type, listener);
  return () => document.removeEventListener(type, listener);
}
