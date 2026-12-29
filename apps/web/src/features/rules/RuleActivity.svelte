<script lang="ts">
  import { onDestroy, untrack } from "svelte";
  import { errorMessage, isUnauthorized } from "../../shared/api";
  import { dateTime } from "../../shared/format";
  import { keepFocus, pageHeading } from "../../shared/focus";
  import type { ChannelNames } from "../../shared/channel-names";
  import {
    rulesApi,
    type RuleSummary,
    type RuleRun,
    type RuleVersion,
    type RunPage,
    type RunFilter,
  } from "../../shared/rules-api";
  import Button from "../../ui/Button.svelte";
  import FactRows from "../../ui/FactRows.svelte";
  import { runGroups, lines, runFacts } from "./activity";
  import { totals } from "./overview";
  let {
    rule,
    channels,
    onexpired,
  }: { rule: RuleSummary; channels: ChannelNames; onexpired: () => void } =
    $props();
  let filter = $state<RunFilter>("all");
  let page = $state.raw<RunPage | null>(null);
  let runs = $state.raw<RuleRun[]>([]);
  let pending = $state(false);
  let error = $state("");
  let status = $state("");
  let loadingVersion = $state("");
  let versionError = $state.raw<{ id: string; message: string } | null>(null);
  let expanded = $state.raw<{ id: string; version: RuleVersion } | null>(null);
  let read: AbortController | undefined;
  let versionRead: AbortController | undefined;
  const names = $derived({
    all: "All",
    acted: rule.transmits ? "Sent" : "Acted",
    skipped: "Skipped",
  });
  const groups = $derived(runGroups(runs, filter));
  const now = $derived.by(() => {
    void runs;
    return new Date().toISOString();
  });
  async function load(more = false, announce = false, background = false) {
    read?.abort();
    const controller = new AbortController();
    read = controller;
    if (!background) {
      pending = true;
      error = status = "";
    }
    if (!more && !background) {
      versionRead?.abort();
      versionError = null;
      loadingVersion = "";
      expanded = null;
      runs = [];
      page = null;
    }
    try {
      const next = await rulesApi.runs(
        rule.id,
        more ? (page?.next_after ?? undefined) : undefined,
        controller.signal,
        filter,
      );
      if (controller.signal.aborted) return;
      // A live update can change the reply or the count of an existing summary.
      // Keep older pages beyond the last row shared with the refreshed page.
      const overlap =
        background && next.next_after
          ? runs.findIndex((item) => item.id === next.next_after)
          : -1;
      const keep = overlap >= 0 && page && overlap < runs.length - 1;
      page = keep ? { ...next, next_after: page?.next_after ?? null } : next;
      runs = more
        ? [...runs, ...next.runs]
        : keep
          ? [...next.runs, ...runs.slice(overlap + 1)]
          : next.runs;
      error = "";
      if (announce) {
        const count = groups.reduce((sum, item) => sum + item.count, 0);
        status = `${names[filter]}: ${next.next_after || (filter !== "all" && next.counts_incomplete) ? "at least " : ""}${count} ${count === 1 ? "run" : "runs"} shown.`;
      }
    } catch (failure) {
      if (controller.signal.aborted) return;
      if (isUnauthorized(failure)) onexpired();
      else error = errorMessage(failure);
    } finally {
      if (!controller.signal.aborted) pending = false;
    }
  }
  async function toggleVersion(run: RuleRun) {
    versionRead?.abort();
    versionError = null;
    loadingVersion = "";
    if (expanded?.id === run.id) {
      expanded = null;
      return;
    }
    const controller = new AbortController();
    versionRead = controller;
    loadingVersion = run.id;
    try {
      const version = await rulesApi.version(
        rule.id,
        run.version,
        controller.signal,
      );
      if (!controller.signal.aborted) expanded = { id: run.id, version };
    } catch (failure) {
      if (controller.signal.aborted) return;
      if (isUnauthorized(failure)) onexpired();
      else versionError = { id: run.id, message: errorMessage(failure) };
    } finally {
      if (!controller.signal.aborted) loadingVersion = "";
    }
  }
  $effect(() => {
    void rule.last_run;
    untrack(() => {
      if (!error && !pending) void load(false, false, !!page);
    });
  });
  onDestroy(() => {
    read?.abort();
    versionRead?.abort();
  });
</script>

<p class="metadata"><bdi>{rule.name || "Rule without a name"}</bdi></p>
{#if page}
  <p class="metadata">
    {totals(page, rule.transmits)} in the last 24 hours.
    {#if rule.unmatched}{rule.unmatched}
      {rule.unmatched === 1 ? "event" : "events"} did not match.{/if}
  </p>
{/if}
<div class="rule-filter" role="group" aria-label="Filter activity">
  {#each ["all", "acted", "skipped"] as key (key)}
    {const choice = key as RunFilter}
    <Button
      aria-pressed={filter === choice}
      onclick={() => {
        filter = choice;
        void load(false, true);
      }}
    >
      {names[choice]}
    </Button>
  {/each}
</div>
<p class="action-status" role="status">
  {pending ? "Loading activity…" : status}
</p>
<p class="field-error" role="alert">{error}</p>
{#if error}
  <Button
    onclick={() => void keepFocus(() => load(!!page, true), [pageHeading])}
  >
    Try again
  </Button>
{:else if page && !groups.length}
  <p>
    {filter === "all"
      ? rule.status === "enabled"
        ? "No activity yet."
        : "No activity yet. Runs appear here after the rule is turned on."
      : `No ${names[filter].toLowerCase()} runs in this list.`}
  </p>
{/if}
<ol class="rule-activity-list">
  {#each groups as group (group.first.id)}
    {const run = $derived(group.first)}
    {const text = $derived(
      lines(group, now, filter, !!page?.next_after && group === groups.at(-1)),
    )}
    {const version = $derived(
      expanded?.id === run.id ? expanded.version : null,
    )}
    <li>
      <details class="fold rule-activity-item">
        <summary>
          <span>
            <strong>{text[0]}</strong><span class="metadata">{text[1]}</span>
          </span>
        </summary>
        {#if group.count > 1 && run.outcome !== "summary"}<p class="metadata">
            Details of the latest run
          </p>{/if}
        <FactRows facts={runFacts(group, channels)} />
        <Button
          variant="quiet"
          pending={loadingVersion === run.id}
          aria-expanded={!!version}
          onclick={() =>
            void keepFocus(() => toggleVersion(run), [pageHeading])}
        >
          {version ? "Hide" : "Show"} rule version {run.version}
        </Button>
        {#if loadingVersion === run.id}
          <p class="metadata" role="status">Loading rule version…</p>
        {/if}
        {#if versionError?.id === run.id}
          <p class="field-error" role="alert">{versionError.message}</p>
        {/if}
        {#if version}
          <p class="metadata">Enabled {dateTime(version.enabled_at)}</p>
          <pre class="rule-json">{JSON.stringify(
              version.definition,
              null,
              2,
            )}</pre>
        {/if}
      </details>
    </li>
  {/each}
</ol>
{#if page?.next_after && !error}
  <Button
    {pending}
    onclick={() =>
      void keepFocus(
        () => load(true, true),
        [
          () =>
            document.querySelector(".rule-activity-list li:last-child summary"),
          pageHeading,
        ],
      )}
  >
    Load older runs
  </Button>
{/if}
