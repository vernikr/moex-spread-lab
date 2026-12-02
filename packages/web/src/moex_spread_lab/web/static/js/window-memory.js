import { state, targetKey } from './state.js';
import { formKey, leafPlan, proofPlanKey } from './strategy-plans.js';

// Row history is independent of the editor draft and of which result is cached.
export function windowPlan(leaf) {
  if (leaf.key === state.leafId) return leafPlan(leaf);
  const saved = state.windowSnapshots.get(leaf.key) || state.windowPlans.get(leaf.key);
  if (saved) return { req: structuredClone(saved.req), common: saved.common };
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
