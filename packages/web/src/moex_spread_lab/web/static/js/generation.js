export function createGeneration() {
  let current = 0;
  return Object.freeze({
    next: () => ++current,
    isCurrent: token => token === current,
  });
}

export const generations = Object.freeze({
  analysis: createGeneration(),
  windows: createGeneration(),
  profile: createGeneration(),
  search: createGeneration(),
  settings: createGeneration(),
  status: createGeneration(),
});
