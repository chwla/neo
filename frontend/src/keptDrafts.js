/**
 * What is typed into a form and not saved, kept while other parts of Neo are open.
 * In memory only: signing out or in reloads the page, and with it this is gone.
 */
const kept = new Map();

export function keepDraft(key, draft) {
  if (!key) return;
  if (draft) kept.set(key, draft);
  else kept.delete(key);
}

export const keptDraft = (key) => kept.get(key) ?? null;
