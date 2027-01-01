/** Tracks whether live message state changed since the last check. */
export function createMessageChangeTracker(initialRevision = 0): {
  check(cursor: string | null | undefined, revision: number): boolean;
  reset(revision?: number): void;
} {
  let lastCursor: string | null | undefined;
  let lastRevision = initialRevision;
  return {
    check(cursor, revision) {
      const next = cursor ?? null;
      const changed =
        revision !== lastRevision ||
        (lastCursor !== undefined && next !== null && next !== lastCursor);
      lastRevision = revision;
      if (next !== null) lastCursor = next;
      return changed;
    },
    reset(revision = lastRevision) {
      lastCursor = undefined;
      lastRevision = revision;
    },
  };
}
