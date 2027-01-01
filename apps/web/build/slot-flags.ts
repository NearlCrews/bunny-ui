import type { Plugin } from "vite";

const FLAGS = /,?\s*\$\$slots: \{(?:\s*(?:\w+|"[^"]*"): true,?)+\s*\}/g;
/** What the compiler writes for a component that still has slots, which reads the flags. */
const READS_SLOTS = /\$\.slot\(|sanitize_slots|\$\$props\.\$\$slots/;

/**
 * Svelte tells each component which content it gets, although only the slots of Svelte 4
 * ask for it. This application uses snippets, so nothing reads these flags.
 */
export function withoutSlotFlags(code: string): string {
  if (READS_SLOTS.test(code))
    throw new Error("Use a snippet instead of a slot.");
  return code.replace(FLAGS, "");
}

export function dropSlotFlags(): Plugin {
  return {
    name: "drop-slot-flags",
    apply: "build",
    enforce: "post",
    transform: {
      filter: { id: /\.svelte$/ },
      handler: (code) => ({ code: withoutSlotFlags(code), map: null }),
    },
  };
}
