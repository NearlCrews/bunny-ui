<script lang="ts">
  import Button from "../../ui/Button.svelte";
  import type { WorkspaceEmptyState } from "./empty-states";

  let {
    empty,
    paused,
    onclear,
  }: {
    empty: WorkspaceEmptyState | null;
    paused: boolean;
    onclear?: () => void;
  } = $props();
</script>

{#if empty}
  <div class="empty-state" data-empty-kind={empty.kind}>
    <h2>{empty.title}</h2>
    <p>{empty.body}</p>
    {#if empty.detail}<p class="metadata">{empty.detail}</p>{/if}
    {#if empty.actionKind === "sources"}
      <div class="actions">
        <a class="ui-button button-primary" href={empty.actionHref}>
          {empty.actionLabel}
        </a>
      </div>
    {:else if empty.actionKind === "clear_filters" && onclear}
      <div class="actions">
        <Button onclick={onclear} disabled={paused}>{empty.actionLabel}</Button>
      </div>
    {/if}
  </div>
{/if}
