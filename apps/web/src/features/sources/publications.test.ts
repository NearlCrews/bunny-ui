import { expect, it } from "vitest";
import type { AccessKey, Publication } from "../../shared/publications-api";
import {
  canRetry,
  labelError,
  nameChange,
  nameFacts,
  nameLine,
  nameProblem,
  nameStateLabel,
  needsToken,
  tokenAction,
  tokenFacts,
  tokenProblem,
  tokenUsable,
} from "./publications";

const name = (changes: Partial<Publication> = {}): Publication => ({
  id: "one",
  revision: 1,
  virtual_node_id: "endpoint",
  label: "ht-ridge",
  wanted: true,
  binding: { source_id: "radio", radio_node_id: "!1234abcd" },
  state: "published",
  ...changes,
});
const now = Date.parse("2026-12-25T12:00:00Z");
const token = (changes: Partial<AccessKey> = {}): AccessKey => ({
  stored: true,
  revision: 1,
  state: "valid",
  expires_at: "2027-03-25T12:00:00Z",
  ...changes,
});

it("never calls an unknown state published", () => {
  expect(nameStateLabel(name())).toBe("Published");
  expect(nameStateLabel(name({ state: "unknown" }))).toBe("Not confirmed");
  expect(nameStateLabel(name({ state: "from_a_later_version" }))).toBe(
    "Not confirmed",
  );
});

it("says what is wrong only when something is", () => {
  for (const state of ["published", "off", "starting", "retiring"])
    expect(nameProblem(name({ state }), true)).toBe("");
  expect(nameProblem(name({ state: "connecting" }), true)).toBe("");
  for (const state of [
    "waiting_for_key",
    "name_conflict",
    "binding_changed",
    "port_closed",
    "expired",
    "removed",
    "tag_refused",
    "unavailable",
    "unknown",
  ])
    expect(nameProblem(name({ state }), true)).not.toBe("");
});

it("names the address that Tailscale gave to a taken name", () => {
  const problem = nameProblem(
    name({
      state: "name_conflict",
      status: { full_name: "ht-ridge-1.fictional.ts.net" },
    }),
    true,
  );
  expect(problem).toContain("ht-ridge-1.fictional.ts.net");
  expect(problem).toContain("already has ht-ridge");
});

it("says why a name waits, and which way out it has", () => {
  const waiting = (code: string) =>
    name({ state: "waiting_for_key", status: { code } });
  expect(nameProblem(waiting("access_key_missing"), true)).toContain(
    "Add a Tailscale token",
  );
  expect(nameProblem(waiting("access_key_expired"), true)).toContain("expired");
  // Another try cannot help while the token is the reason.
  expect(canRetry(waiting("access_key_missing"))).toBe(false);
  expect(nameProblem(waiting("key_not_accepted"), true)).toContain("Try again");
  expect(canRetry(waiting("key_not_accepted"))).toBe(true);
  expect(canRetry(name({ state: "removed" }))).toBe(true);
  expect(canRetry(name())).toBe(false);
});

it("tells a closed virtual node from a service that does not listen", () => {
  const closed = name({ state: "port_closed" });
  expect(nameProblem(closed, false)).toContain("turn this connection on");
  expect(nameProblem(closed, true)).toContain("connectors service");
});

it("sorts the names of one virtual node into the steps of a change", () => {
  const old = name();
  const next = name({ id: "two", label: "ht-cove", replaces_id: "one" });
  const other = name({ id: "three", virtual_node_id: "another" });
  expect(nameChange([next, old, other], "endpoint")).toEqual({
    current: old,
    next,
    leaving: [],
  });
  const leaving = { ...old, state: "retiring" };
  expect(nameChange([leaving, next], "endpoint")).toEqual({
    current: next,
    next: null,
    leaving: [leaving],
  });
  expect(nameChange([next], "endpoint")).toEqual({
    current: next,
    next: null,
    leaving: [],
  });
  expect(nameChange([other], "endpoint").current).toBeNull();
});

it("accepts only a name that Tailscale would keep", () => {
  for (const value of ["ht-ridge", "HT-Ridge ", "a", "a".repeat(40)])
    expect(labelError(value)).toBe("");
  for (const value of ["", "-ridge", "ridge-", "ht.ridge", "a".repeat(41)])
    expect(labelError(value)).not.toBe("");
});

it("warns before the token expires, and after Tailscale refuses it", () => {
  expect(tokenProblem(token(), now)).toBe("");
  expect(
    tokenProblem(token({ expires_at: "2027-01-02T12:00:00Z" }), now),
  ).toContain("in 8 days");
  expect(
    tokenProblem(token({ expires_at: "2026-12-26T06:00:00Z" }), now),
  ).toContain("within a day");
  for (const state of ["expired", "refused", "unreadable"]) {
    expect(tokenProblem(token({ state }), now)).toContain(
      "Existing names keep working",
    );
    expect(tokenUsable(token({ state }))).toBe(false);
  }
  expect(tokenProblem({ stored: false }, now)).toBe("");
  expect(tokenUsable(null)).toBe(false);
  expect(tokenUsable(token({ state: "unreachable" }))).toBe(true);
});

it("says in one line what became of the names, and hides them from a viewer", () => {
  const at = { id: "endpoint", on: true };
  const line = (names: Publication[], show = true) => nameLine(names, at, show);
  expect(line([])).toBe("For other networks");
  expect(nameLine([], { ...at, on: false }, true)).toBe("None");
  expect(line([name()])).toBe("ht-ridge, published");
  expect(line([name()], false)).toBe("Published");
  expect(line([name({ state: "expired" })])).toBe(
    "ht-ridge, sign-in expired. Needs a look.",
  );
  expect(line([name({ state: "expired" })], false)).toBe("Sign-in expired");
  const next = name({ id: "two", label: "ht-cove", replaces_id: "one" });
  expect(line([name(), next])).toBe("The name is changing");
  expect(line([name({ state: "retiring" })])).toBe("ht-ridge, deleting");
  expect(line([name({ virtual_node_id: "other" })])).toBe("For other networks");
});

it("claims a closed port or a lost connection only after a report", () => {
  const status = { tailnet: "connected", port_open: true };
  expect(nameFacts(name({ status }))).toEqual([
    ["Port", "4403, open"],
    ["Tailscale", "Connected"],
  ]);
  expect(nameFacts(name({ state: "port_closed", status: {} }))).toEqual([
    ["Port", "4403, closed"],
    ["Tailscale", "Not connected"],
  ]);
  for (const state of ["starting", "unknown", "unavailable", "off"])
    expect(nameFacts(name({ state }))).toEqual([["Port", "4403"]]);
});

it("sends a person to the token only when saving one helps", () => {
  const waiting = (code: string) =>
    needsToken(name({ state: "waiting_for_key", status: { code } }));
  for (const reason of ["missing", "refused", "expired", "unreadable"])
    expect(waiting(`access_key_${reason}`)).toBe(true);
  expect(waiting("access_key_unreachable")).toBe(false);
  expect(waiting("device_refused")).toBe(false);
  expect(needsToken(name())).toBe(false);
  expect(tokenAction(token())).toBe("Replace the Tailscale token");
  expect(tokenAction(token({ stored: false }))).toBe("Add a Tailscale token");
  expect(tokenFacts({ stored: false, state: "missing" })).toEqual([
    ["Stored token", "None"],
  ]);
  expect(tokenFacts(token()).map(([label]) => label)).toEqual([
    "Stored token",
    "Expires",
  ]);
});
