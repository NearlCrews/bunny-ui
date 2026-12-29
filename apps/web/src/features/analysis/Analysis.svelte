<script lang="ts">
  import { onMount, untrack } from "svelte";
  import {
    analysisApi,
    type Subject,
    type ThreadSummary,
  } from "../../shared/analysis-api";
  import type {
    AnalysisSession,
    WorkspaceSource,
    WorkspaceView,
  } from "../../shared/analysis-session";
  import {
    errorMessage,
    isPermissionDenied,
    isUnauthorized,
  } from "../../shared/api";
  import { keepFocus, pageHeading } from "../../shared/focus";
  import { dateTime, shortTime } from "../../shared/format";
  import { onRefreshRequested } from "../../shared/pending-refresh";
  import Advanced from "../../ui/Advanced.svelte";
  import Button from "../../ui/Button.svelte";
  import LinkRow from "../../ui/LinkRow.svelte";
  import ConfirmDialog from "../../ui/ConfirmDialog.svelte";
  import Conversation from "./Conversation.svelte";
  import { threadStateText } from "./labels";

  let {
    threadId,
    view,
    look,
    session = $bindable(),
    permissions,
    onnavigate,
    onvisit,
    onreveal,
    onrule,
    onexpired,
  }: {
    /** The question thread in the address, or null for a new question. */
    threadId: string | null;
    /** What the map shows now. */
    view: WorkspaceView | null;
    /** The first radio that needs a look. */
    look: WorkspaceSource["look"];
    session: AnalysisSession;
    permissions: readonly string[];
    onnavigate: (event: MouseEvent, path: string) => void;
    onvisit: (path: string, moveFocus?: boolean) => void;
    onreveal: (subject: Subject) => string;
    onrule: (template: string, nodeId: string | null) => void;
    onexpired: () => void;
  } = $props();

  let threads = $state.raw<ThreadSummary[] | null>(null);
  let error = $state("");
  let deleting = $state(false);
  let working = $state(false);
  let deleteError = $state("");
  let status = $state("");
  let controller: AbortController | undefined;
  const selected = $derived(threads?.find((item) => item.id === threadId));

  async function load(): Promise<void> {
    controller?.abort();
    const { signal } = (controller = new AbortController());
    try {
      const next = await analysisApi.threads(signal);
      if (signal.aborted) return;
      threads = next;
      error = "";
    } catch (failure) {
      if (signal.aborted) return;
      if (isUnauthorized(failure)) onexpired();
      else if (!isPermissionDenied(failure)) error = errorMessage(failure);
    }
  }

  onMount(() => {
    void load();
    const stop = onRefreshRequested(() => void load());
    return () => {
      stop();
      controller?.abort();
    };
  });

  // The address decides which thread is open. Unsent text stays.
  $effect(() => {
    const id = threadId;
    untrack(() => {
      if (session.threadId === id) return;
      session.threadId = id;
      session.scope = null;
    });
  });

  async function remove(): Promise<void> {
    if (!threadId || working) return;
    working = true;
    deleteError = "";
    try {
      await analysisApi.deleteThread(threadId);
      deleting = false;
      status = "Question thread deleted.";
      onvisit("/analysis");
      await load();
    } catch (failure) {
      if (isUnauthorized(failure)) onexpired();
      else deleteError = errorMessage(failure);
    } finally {
      working = false;
    }
  }
</script>

{#snippet failed()}
  <p class="field-error" role="alert">{error}</p>
  <Button onclick={() => void keepFocus(load, [pageHeading])}>
    Reload earlier questions
  </Button>
{/snippet}

{#snippet earlier()}
  {#if error}
    {@render failed()}
  {:else if threads?.length}
    <Advanced label="Earlier questions">
      <ul class="link-rows">
        {#each threads as item (item.id)}<LinkRow
            title={item.question}
            detail={`${threadStateText(item.state)}, ${shortTime(item.updated_at, new Date(), true)}`}
            href={`/analysis/${item.id}`}
            {onnavigate}
          />{/each}
      </ul>
    </Advanced>
  {/if}
{/snippet}

{#snippet more()}
  <ul class="link-rows">
    <LinkRow
      title="Calculated facts"
      detail="Compare periods, links, and weather without AI"
      href="/analysis/facts"
      {onnavigate}
    />
  </ul>
  {#if threadId}
    {#if selected}<p class="metadata">
        BunnyUI deletes this thread on {dateTime(selected.expires_at)}.
      </p>{:else if error}{@render failed()}{/if}
    <Button
      variant="danger"
      onclick={() => {
        deleteError = "";
        deleting = true;
      }}
    >
      Delete thread
    </Button>
  {/if}
{/snippet}

<section class="page-parts">
  <h1 id="page-heading" tabindex="-1">Ask about your mesh</h1>
  <p class="action-status" role="status">{status}</p>
  <Conversation
    bind:session
    {view}
    {look}
    {permissions}
    {earlier}
    {more}
    {onnavigate}
    {onreveal}
    {onrule}
    {onexpired}
    onthread={(id) => onvisit(id ? `/analysis/${id}` : "/analysis", false)}
    onchanged={() => void load()}
  />
</section>

<ConfirmDialog
  open={deleting}
  title="Delete this question thread?"
  description="The questions, the answers, their facts, and the data that was sent are deleted from BunnyUI. This cannot be undone. The cost stays in the spending record."
  action="Delete thread"
  pending={working}
  pendingLabel="Deleting…"
  error={deleteError}
  focusFallback={pageHeading}
  onconfirm={() => void remove()}
  oncancel={() => {
    deleting = false;
  }}
/>
