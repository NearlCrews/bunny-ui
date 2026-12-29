<script lang="ts">
  import type { HTMLButtonAttributes } from "svelte/elements";
  let {
    variant = "secondary",
    pending = false,
    children,
    ...rest
  }: HTMLButtonAttributes & {
    variant?: "primary" | "secondary" | "quiet" | "danger";
    pending?: boolean;
  } = $props();
</script>

<button
  {...rest}
  class={["ui-button", `button-${variant}`, rest.class]}
  type={rest.type ?? "button"}
  disabled={rest.disabled || pending}
  aria-busy={pending || undefined}
>
  {@render children?.()}
</button>
