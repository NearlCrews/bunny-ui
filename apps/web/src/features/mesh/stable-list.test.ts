import { describe, expect, it } from "vitest";
import {
  acceptStableList,
  createStableList,
  syncStableList,
} from "./stable-list";

const item = (id: string, label = id) => ({ id, label });
const ids = (items: readonly { id: string }[]) => items.map(({ id }) => id);

describe("a list that does not move under the pointer", () => {
  it("refreshes values in place without a notice", () => {
    const state = syncStableList(
      createStableList([item("a"), item("b")], ""),
      [item("a", "new"), item("b")],
      "",
    );
    expect(state.presented).toEqual([item("a", "new"), item("b")]);
    expect(state.hasPendingChanges).toBe(false);
  });

  it("holds additions, removals, and another order back until a person accepts them", () => {
    const first = createStableList([item("a"), item("b"), item("c")], "");
    const held = syncStableList(
      first,
      [item("d"), item("b", "new"), item("a")],
      "",
    );
    expect(ids(held.presented)).toEqual(["a", "b", "c"]);
    expect(held.presented[1]?.label).toBe("new");
    expect(held).toMatchObject({ pendingAdded: 1, hasPendingChanges: true });

    // Newer data that matches the shown rows leaves nothing to accept.
    expect(
      syncStableList(held, [item("a"), item("b"), item("c")], ""),
    ).toMatchObject({ pendingAdded: 0, hasPendingChanges: false });

    const accepted = acceptStableList(held);
    expect(ids(accepted.presented)).toEqual(["d", "b", "a"]);
    expect(accepted.hasPendingChanges).toBe(false);
  });

  it("does not call another order a new row", () => {
    expect(
      syncStableList(
        createStableList([item("a"), item("b")], ""),
        [item("b"), item("a")],
        "",
      ),
    ).toMatchObject({ pendingAdded: 0, hasPendingChanges: true });
  });

  it("shows the result of another filter, and the first rows, at once", () => {
    const state = createStableList([item("a"), item("b")], "");
    const filtered = syncStableList(state, [item("b")], "protocol=meshcore");
    expect(ids(filtered.presented)).toEqual(["b"]);
    expect(filtered.hasPendingChanges).toBe(false);
    const first = syncStableList(createStableList([], ""), [item("a")], "");
    expect(ids(first.presented)).toEqual(["a"]);
    expect(first.hasPendingChanges).toBe(false);
  });
});
