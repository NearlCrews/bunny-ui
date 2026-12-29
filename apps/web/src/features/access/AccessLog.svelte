<script lang="ts">
  import { onDestroy } from "svelte";
  import {
    api,
    errorMessage,
    isUnauthorized,
    past24Hours,
  } from "../../shared/api";
  import {
    auditActionLabel,
    auditResultLabel,
  } from "../../shared/audit-labels";
  import { elementById, keepFocus } from "../../shared/focus";
  import { dateTime } from "../../shared/format";
  import { appendUnique } from "../../shared/pagination";
  import { onRefreshRequested } from "../../shared/pending-refresh";
  import type { AuditEntry } from "../../shared/types";
  import Button from "../../ui/Button.svelte";

  let { onexpired }: { onexpired: () => void } = $props();

  const heading = [elementById("access-log-heading")];
  const targets: Record<string, string | undefined> = {
    owner: "Owner account",
    all: "All browsers and keys",
  };
  let range = past24Hours();
  let entries = $state.raw<AuditEntry[] | null>(null);
  let cursor = $state<string | null>(null);
  let error = $state("");
  let loading = $state(false);
  /** A person who opened more pages keeps them. */
  let more = false;
  let reading: AbortController | undefined;

  async function load(next = false): Promise<void> {
    more = next;
    reading?.abort();
    const { signal } = (reading = new AbortController());
    loading = true;
    if (!next) range = past24Hours();
    try {
      const page = await api.audit(
        range,
        (next && cursor) || undefined,
        signal,
      );
      if (signal.aborted) return;
      entries =
        next && entries ? appendUnique(entries, page.items) : page.items;
      cursor = page.next_cursor;
      error = "";
    } catch (failure) {
      if (signal.aborted) return;
      if (isUnauthorized(failure)) onexpired();
      error = errorMessage(failure);
    } finally {
      if (!signal.aborted) loading = false;
    }
  }

  void load();
  const stopRefreshRequests = onRefreshRequested(() => {
    if (error || !more) void keepFocus(() => load(), heading);
  });
  onDestroy(() => {
    reading?.abort();
    stopRefreshRequests();
  });
</script>

<section
  class="page-column"
  aria-labelledby="access-log-heading"
  aria-busy={loading}
>
  <h2 id="access-log-heading" tabindex="-1">The last 24 hours</h2>
  {#if entries?.length}<ul class="link-rows" aria-label="The last 24 hours">
      {#each entries as entry (entry.id)}
        {const what = $derived(auditActionLabel(entry.action))}
        {const target = $derived(entry.target_id ?? "")}
        <li class="link-row link-row-static">
          <strong>{what}</strong>
          <span class="metadata">
            {auditResultLabel(entry.result)}, {dateTime(entry.occurred_at)}
          </span>
          <span class="metadata">
            {#if targets[target] || !target}
              {targets[target] ?? "BunnyUI"}
            {:else}<code><bdi>{target}</bdi></code>{/if}
            {#if what !== entry.action}<code>({entry.action})</code>{/if}
          </span>
        </li>
      {/each}
    </ul>
  {:else if entries}<p class="metadata">Nothing happened.</p>
  {:else if !error}<p class="metadata" role="status">Loading…</p>{/if}
  {#if error}<p class="field-error" role="alert">{error}</p>{/if}
  <div class="actions">
    {#if cursor && !error}<Button
        pending={loading}
        onclick={() => void keepFocus(() => load(true), heading)}
      >
        Show more
      </Button>{/if}
    <Button
      pending={loading}
      onclick={() => void keepFocus(() => load(), heading)}
    >
      {error ? "Try again" : "Refresh"}
    </Button>
  </div>
</section>
