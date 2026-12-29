<script lang="ts">
  import {
    clockTime,
    connectionWords,
    type Look,
    shortAgo,
  } from "./radio-words";
  import type { WorkspaceNode } from "./types";

  let {
    node,
    look = null,
    now,
    frozen = false,
    onselect,
  }: {
    node: WorkspaceNode;
    look?: Look | null;
    /** The time that the ages count from. */
    now: string;
    /** Nothing new arrives, so the row shows times of day. */
    frozen?: boolean;
    onselect: (id: string) => void;
  } = $props();

  const at = $derived(
    !node.last_heard
      ? ""
      : frozen
        ? clockTime(node.last_heard, now)
        : shortAgo(node.last_heard, now),
  );
</script>

<li>
  <button
    type="button"
    class="radio-row"
    data-node-id={node.id}
    onclick={() => onselect(node.id)}
  >
    <strong><bdi>{node.name}</bdi></strong>
    <span class="metadata">{look?.text ?? connectionWords(node)}</span>
    <span class={["radio-row-value", { "fact-look": look?.value }]}>
      {#if look?.value}<span class="sr-only">Needs a look:</span>
        {look.value}{:else}{at}{/if}
    </span>
  </button>
</li>
