"""Small observable UI state store shared by independent browser modules."""
const current = {
  selectedModel: null,
  activeSource: null,
  scanJob: null,
  scanProgress: null,
};
const listeners = new Set();

export function getState() {
  return { ...current };
}

export function updateState(patch) {
  Object.assign(current, patch);
  const snapshot = getState();
  for (const listener of listeners) listener(snapshot);
  return snapshot;
}

export function subscribe(listener) {
  listeners.add(listener);
  return () => listeners.delete(listener);
}
