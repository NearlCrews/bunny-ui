import { expect, it } from "vitest";
import { keyWords, publicKey } from "./key-words";

const key = btoa(String.fromCharCode(...Array(32).fill(7)));
const view = {
  conflict: false,
  public_key: key,
  trust: "unverified_claim",
  unverified_claim: false,
};

it("tells a checked key from a claim, and a conflict from both", () => {
  expect(keyWords(view)).toContain("Nobody has checked");
  expect(keyWords({ ...view, trust: "signature_verified" })).toContain(
    "proved",
  );
  expect(
    keyWords({ ...view, trust: "operator_pinned", unverified_claim: true }),
  ).toBe(
    "An administrator chose this key. BunnyUI also heard another key without proof, and ignored it.",
  );
  expect(keyWords({ ...view, conflict: true })).toContain("two different keys");
  expect(keyWords({ ...view, public_key: null })).toContain("not heard a key");
});

it("takes a pasted key with line breaks, and nothing else", () => {
  expect(publicKey(` ${key.slice(0, 20)}\r\n${key.slice(20)}\n`)).toBe(key);
  for (const text of [
    "",
    "not a key",
    key.slice(4),
    btoa("\0".repeat(32)),
    `${key.slice(0, 10)} ${key.slice(10)}`,
  ])
    expect(publicKey(text)).toBeNull();
});
