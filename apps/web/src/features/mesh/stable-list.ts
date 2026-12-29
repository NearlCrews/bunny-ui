export interface StableListItem {
  readonly id: string;
}

export interface StableListState<T extends StableListItem> {
  readonly contextKey: string;
  readonly presented: readonly T[];
  readonly latest: readonly T[];
  readonly pendingAdded: number;
  readonly hasPendingChanges: boolean;
}

export function createStableList<T extends StableListItem>(
  items: readonly T[],
  contextKey: string,
): StableListState<T> {
  const presented = [...items];
  return {
    contextKey,
    presented,
    latest: presented,
    pendingAdded: 0,
    hasPendingChanges: false,
  };
}

/** Rows keep their place and take new values. Other changes wait for the person. */
export function syncStableList<T extends StableListItem>(
  state: StableListState<T>,
  incoming: readonly T[],
  contextKey: string,
): StableListState<T> {
  if (contextKey !== state.contextKey || !state.presented.length)
    return createStableList(incoming, contextKey);
  const byId = new Map(incoming.map((item) => [item.id, item]));
  const shown = new Set(state.presented.map((item) => item.id));
  return {
    contextKey,
    presented: state.presented.map((item) => byId.get(item.id) ?? item),
    latest: [...incoming],
    pendingAdded: incoming.filter((item) => !shown.has(item.id)).length,
    hasPendingChanges:
      incoming.length !== state.presented.length ||
      incoming.some((item, index) => item.id !== state.presented[index]?.id),
  };
}

export const acceptStableList = <T extends StableListItem>(
  state: StableListState<T>,
): StableListState<T> => createStableList(state.latest, state.contextKey);
