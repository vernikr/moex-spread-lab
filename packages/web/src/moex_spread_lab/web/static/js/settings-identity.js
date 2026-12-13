import { DEFAULT_OPTUNA_STARTUP_TRIALS, DEFAULT_OPTUNA_TRIALS } from './constants.js';

const EXECUTION_FIELDS = [
  'validation_percent',
  'slippage_ticks',
  'entry_volume_cap_percent',
  'initial_capital_rub',
  'liquidity_period',
  'liquidity_timeframe',
  'timeframe',
  'price_fill',
  'random_seed',
  'margin_method',
];
const ALL_FIELDS = [
  ...EXECUTION_FIELDS,
  'optuna_trials',
  'search_start_parameters',
  'optuna_startup_trials',
  'search_parameter_bounds',
];

function canonicalJson(value) {
  return JSON.stringify(value, (_, current) =>
    current && typeof current === 'object' && !Array.isArray(current)
      ? Object.fromEntries(Object.keys(current).sort().map(key => [key, current[key]]))
      : current,
  );
}

function settingValue(settings, field) {
  switch (field) {
    case 'margin_method':
      return settings.margin_method || 'constant_10pct_larger_leg';
    case 'optuna_trials':
      return settings.optuna_trials ?? DEFAULT_OPTUNA_TRIALS;
    case 'optuna_startup_trials':
      return settings.optuna_startup_trials ?? DEFAULT_OPTUNA_STARTUP_TRIALS;
    case 'search_start_parameters':
    case 'search_parameter_bounds':
      return canonicalJson(settings[field] || {});
    default:
      return settings[field];
  }
}

function settingsKey(settings, fields) {
  return JSON.stringify(fields.map(field => settingValue(settings, field)));
}

export const executionSettingsKey = settings => settingsKey(settings, EXECUTION_FIELDS);
export const allSettingsKey = settings => settingsKey(settings, ALL_FIELDS);
