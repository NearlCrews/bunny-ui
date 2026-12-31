import type { Selection, WorkspaceLink } from "./types";

/**
 * The radio whose lines the drawing shows as opened. It stays while one of its
 * lines is selected, so that its other lines do not vanish.
 */
export function openedRadio(
  opened: string | null,
  selection: Selection,
  /** The selected line, if it is known. */
  link: Pick<WorkspaceLink, "transmitter" | "receiver"> | null,
): string | null {
  if (selection?.kind === "node") return selection.id;
  return selection?.kind === "link" &&
    (link?.transmitter === opened || link?.receiver === opened)
    ? opened
    : null;
}
