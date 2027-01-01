<script lang="ts">
  import type { Snippet } from "svelte";
  import { onEscape } from "./labels";
  import MessageIcon from "./MessageIcon.svelte";

  let {
    label,
    title = label,
    closeLabel,
    closeBtn = $bindable(),
    onclose,
    children,
  }: {
    label: string;
    title?: string;
    closeLabel: string;
    closeBtn?: HTMLButtonElement | undefined;
    onclose: () => void;
    children: Snippet;
  } = $props();
</script>

<!-- svelte-ignore a11y_no_noninteractive_element_interactions (Escape closes drawer) -->
<div
  class="message-drawer"
  role="region"
  aria-label={label}
  onkeydown={onEscape(onclose)}
>
  <div class="message-drawer-head">
    <p class="message-drawer-title">{title}</p>
    <button
      bind:this={closeBtn}
      type="button"
      class="messages-icon-btn"
      aria-label={closeLabel}
      onclick={onclose}
    >
      <MessageIcon name="close" />
    </button>
  </div>
  {@render children()}
</div>
