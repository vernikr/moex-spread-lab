import { getStrategyMeta, state, strategyFill, targetKey, timeframeSupported } from './state.js';
import { formKey, leafPlan, proofPlanKey } from './strategy-plans.js';

// A completed selection may carry resolved execution metadata. It is evidence
// for its old run, not an override of newly chosen global research settings.
const RESOLVED_EXECUTION_KEYS = ['initial_capital_rub', 'slippage_ticks', 'execution_reference'];

// Row history is independent of the editor draft and of which result is cached.
export function windowPlan(leaf) {
  if (leaf.key === state.leafId) return leafPlan(leaf);
  const saved = state.windowSnapshots.get(leaf.key) || state.windowPlans.get(leaf.key);
  if (saved) {
    const req = structuredClone(saved.req);
    for (const key of RESOLVED_EXECUTION_KEYS) delete req[key];
    if ('timeframe' in req) req.timeframe = state.preferences.timeframe;
    req.fill = strategyFill(req.strategy);
    return { req, common: saved.common };
  }
  const plan = leafPlan(leaf);
  state.windowPlans.set(leaf.key, { req: structuredClone(plan.req), common: plan.common });
  return plan;
}

export function windowSnapshot(leaf) {
  const saved = state.windowSnapshots.get(leaf.key);
  if (!saved || saved.cacheKey !== proofPlanKey(saved.req)) return null;
  return { ...saved, reading: state.windowReadings.get(saved.cacheKey) };
}

export function rememberWindow(req, reading, common = false) {
  const request = structuredClone(req);
  const cacheKey = proofPlanKey(request);
  state.windowReadings.set(cacheKey, structuredClone(reading));
  state.windowSnapshots.set(targetKey(request), { req: request, common, cacheKey });
  if (reading.status === 'measured') state.formStates.set(formKey(targetKey(request), request.strategy), request);
}

export function rememberGroupWindows(result) {
  if (!result.selected_parameters) return;
  for (const member of result.group?.members || []) {
    if (member.window_reading && member.selection) rememberWindow(member.selection, member.window_reading, true);
  }
}

// After a catalog rebuild (data refresh or timeframe switch) drop memory for windows
// that left the catalog, and plans whose strategy the active timeframe cannot run,
// so later group/search code never dereferences a vanished leaf.
export function pruneWindowMemory() {
  const live = key => state.leaves.has(key);
  const runnable = req => {
    const meta = getStrategyMeta(req?.strategy);
    return !!meta && timeframeSupported(meta);
  };
  for (const key of [...state.checked]) if (!state.leaves.get(key)?.enabled) state.checked.delete(key);
  for (const store of [state.windowSnapshots, state.windowPlans]) {
    for (const [key, saved] of [...store]) if (!live(key) || !runnable(saved.req)) store.delete(key);
  }
  for (const [key, req] of [...state.formStates]) {
    if (!live(key.slice(0, key.lastIndexOf('|'))) || !runnable(req)) state.formStates.delete(key);
  }
  for (const key of [...state.windowReadings.keys()]) {
    let target = '';
    try {
      target = JSON.parse(key)[0];
    } catch (_) {}
    if (!live(target)) state.windowReadings.delete(key);
  }
}
