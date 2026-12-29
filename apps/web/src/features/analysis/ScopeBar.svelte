<script lang="ts">
  import type {
    QuestionScope,
    WorkspaceView,
  } from "../../shared/analysis-session";
  import { elementById, keepFocus } from "../../shared/focus";
  import Button from "../../ui/Button.svelte";
  import {
    emptyView,
    filterNotes,
    period,
    PERIOD_ID,
    periods,
    scopeOf,
    subjectOf,
    viewKey,
  } from "./scope";

  let {
    scope = $bindable(),
    view = null,
    disabled = false,
  }: {
    scope: QuestionScope;
    /** What the workspace shows now, when it is open beside this bar. */
    view?: WorkspaceView | null;
    disabled?: boolean;
  } = $props();

  const notes = $derived(
    filterNotes(scope.view.filters, scope.view.sourceName),
  );
  const changed = $derived(
    view !== null && viewKey(view) !== viewKey(scope.view),
  );
  const limited = $derived(viewKey(scope.view) !== viewKey(emptyView()));
  const mode = $derived(
    scope.days
      ? "Up to now"
      : scope.view.paused
        ? "Paused view"
        : "Past period",
  );

  /** The pressed button disappears when the scope no longer needs it. */
  function choose(next: QuestionScope): void {
    void keepFocus(() => {
      scope = next;
    }, [elementById(PERIOD_ID)]);
  }
</script>

<section class="scope-bar" aria-label="Scope">
  <p class="scope-subject">
    <strong><bdi>{subjectOf(scope.view)}</bdi></strong>
    {#if notes.length}<span class="metadata">{notes.join(", ")}</span>{/if}
  </p>
  <div class="ui-field">
    <label for={PERIOD_ID}>Period</label>
    <select
      id={PERIOD_ID}
      name="period"
      {disabled}
      bind:value={() => scope.days, (days) => (scope = { ...scope, days })}
    >
      {#each periods(scope.view) as option (option.days)}<option
          value={option.days}
        >
          {option.label}
        </option>{/each}
    </select>
  </div>
  <p class="metadata">
    {mode}{scope.days === 0 && scope.view.range
      ? `: ${period(scope.view.range)}`
      : ""}
  </p>
  {#if changed || limited}
    <div class="scope-actions">
      {#if view && changed}<Button
          {disabled}
          onclick={() => {
            if (view) choose(scopeOf(view));
          }}
        >
          Use what the map shows: {subjectOf(view)}
        </Button>{/if}
      {#if limited}<Button
          {disabled}
          onclick={() => choose({ view: emptyView(), days: scope.days || 1 })}
        >
          Ask about every radio
        </Button>{/if}
    </div>
  {/if}
</section>
