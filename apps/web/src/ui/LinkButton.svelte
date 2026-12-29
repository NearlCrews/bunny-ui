<script lang="ts">
  import type { Snippet } from "svelte";
  import Button from "./Button.svelte";

  let {
    href,
    variant = "secondary",
    disabled = false,
    describedby,
    onnavigate,
    children,
  }: {
    href: string;
    variant?: "primary" | "secondary";
    /** Shows a button that does nothing, because a link cannot be turned off. */
    disabled?: boolean;
    /** The ID of the text that says why it is off. */
    describedby?: string;
    onnavigate: (event: MouseEvent, href: string) => void;
    children: Snippet;
  } = $props();
</script>

{#if disabled}
  <Button {variant} disabled aria-describedby={describedby}>
    {@render children()}
  </Button>
{:else}
  <a
    class={["ui-button", `button-${variant}`]}
    {href}
    onclick={(event) => onnavigate(event, href)}
  >
    {@render children()}
  </a>
{/if}
