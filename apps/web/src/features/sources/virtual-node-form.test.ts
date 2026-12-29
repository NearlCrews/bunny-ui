import { expect, it } from "vitest";
import type { VirtualNode } from "../../shared/virtual-nodes-api";
import {
  follow,
  formBody,
  isEdited,
  virtualNodeForm,
} from "./virtual-node-form";

const node = (
  settings: Partial<VirtualNode["settings"]> = {},
  revision = 3,
): VirtualNode => ({
  id: "one",
  revision,
  settings: {
    name: "Fictional endpoint",
    source_id: "radio",
    enabled: true,
    ...settings,
  },
});

it("takes the name from the radio until a person enters one", () => {
  const form = virtualNodeForm(null, "radio", 4404);
  expect(formBody(form, "Harbor Light")).toMatchObject({
    name: "Harbor Light at home",
    source_id: "radio",
    port: 4404,
    lan: true,
    enabled: false,
  });
  form.name = "  My phone ";
  expect(formBody(form, "Harbor Light").name).toBe("My phone");
  form.name = " ";
  expect(formBody(form, "Harbor Light").name).toBe("Harbor Light at home");
});

it("keeps the ID of another radio out of the request while it is not chosen", () => {
  const form = virtualNodeForm(node({ target_node_id: "!0a0b0c0d" }));
  expect(form.remote).toBe(true);
  form.target = " !0A0B0C0E ";
  expect(formBody(form, "Harbor Light").target_node_id).toBe("!0a0b0c0e");
  form.remote = false;
  expect(formBody(form, "Harbor Light").target_node_id).toBeNull();
});

it("notices every answer that would be lost, and an answer that was taken back", () => {
  const start = () => virtualNodeForm(node());
  expect(isEdited(start())).toBe(false);
  const form = start();
  form.values.port = 4405;
  expect(isEdited(form)).toBe(true);
  form.values.port = 4403;
  expect(isEdited(form)).toBe(false);
  for (const change of [
    { name: "Another name" },
    { remote: true },
    { target: "!0a0b0c0d" },
    // The reason of a failure and a save on its way also stay.
    { error: "Fictional outage." },
    { saving: true },
  ])
    expect(isEdited({ ...start(), ...change })).toBe(true);
});

it("follows a change that the same person made, and no other", () => {
  const before = node();
  const after = node({ enabled: false }, 4);
  const form = virtualNodeForm(before);
  form.name = "Half a name";
  const key = form.keys.forBody("body");
  follow(form, before, after);
  expect(form.node?.revision).toBe(4);
  expect(formBody(form, "x")).toMatchObject({
    name: "Half a name",
    enabled: false,
  });
  expect(form.keys.forBody("body")).not.toBe(key);

  // Someone else saved in between, so the next save must still find the conflict.
  const stale = virtualNodeForm(node({}, 2));
  follow(stale, before, after);
  expect(stale.node?.revision).toBe(2);
  const outdated = { ...virtualNodeForm(before), outdated: true };
  follow(outdated, before, after);
  expect(outdated.node).toBe(before);
});
