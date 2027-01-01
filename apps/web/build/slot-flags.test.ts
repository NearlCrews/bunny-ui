import { compile } from "svelte/compiler";
import { expect, it } from "vitest";
import { withoutSlotFlags } from "./slot-flags";

const compiled = (source: string): string =>
  compile(source, { generate: "client", dev: false }).js.code;

it("drops the flags that the compiler adds, and nothing else", () => {
  const code = compiled(
    `<script>import A from "./A.svelte"; let { name } = $props();</script>
    <A {name}>text</A><A>{#snippet other()}x{/snippet}y</A>`,
  );
  expect(code.match(/\$\$slots/g)).toHaveLength(2);
  const shorter = withoutSlotFlags(code);
  expect(shorter).not.toContain("$$slots");
  expect(shorter.replace(/[\s,]/g, "")).toBe(
    code.replace(/\$\$slots: \{[^}]*\}/g, "").replace(/[\s,]/g, ""),
  );
});

it("stops when a component has a slot of Svelte 4", () => {
  expect(() => withoutSlotFlags(compiled("<slot />"))).toThrow("snippet");
});
