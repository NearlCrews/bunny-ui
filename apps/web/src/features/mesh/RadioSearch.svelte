<script lang="ts">
  import { untrack } from "svelte";
  import { errorMessage, request } from "../../shared/api";
  import { heardRadios, wideRange } from "./heard-within";
  import { byRecency, foundRadios, matchesRadio } from "./radio-words";
  import RadioRow from "./RadioRow.svelte";
  import type { MeshState } from "./mesh-state.svelte";
  import type { Workspace, WorkspaceNode } from "./types";

  let {
    mesh,
    data,
    frozen,
    text = $bindable(""),
  }: {
    mesh: MeshState;
    data: Workspace;
    frozen: boolean;
    text?: string;
  } = $props();
  const id = $props.id();
  const LIMIT = 20;
  /** The server knows no "Heard within", so more radios are read and then chosen. */
  const HEARD_LIMIT = 200;
  /** Long enough for the next letter. */
  const PAUSE_MS = 250;

  const wanted = $derived(text.trim());
  /** The list has only a part of a very large mesh, so the server searches. */
  const asks = $derived(
    Boolean(wanted) && data.bounds.nodes_truncated && !data.filters.search,
  );
  const heard = $derived(Number(mesh.heard));
  /** What the answer belongs to. */
  const question = $derived(`${mesh.query}#${heard}#${wanted}`);
  let answer = $state.raw<{
    question: string;
    items: WorkspaceNode[];
    total: number;
  } | null>(null);
  let error = $state("");
  $effect(() => {
    error = "";
    if (!asks) return;
    const asked = question;
    const limit = heard ? HEARD_LIMIT : LIMIT;
    const query = new URLSearchParams([
      ...new URLSearchParams(
        `${mesh.query}${wideRange(
          heard,
          mesh.query,
          untrack(() => data),
        )}`,
      ),
      ["search", wanted],
      ["limit", String(limit)],
    ]);
    const controller = new AbortController();
    const timer = setTimeout(() => {
      request<{ items: WorkspaceNode[]; total: number }>(
        `/workspace/nodes?${query}`,
        { signal: controller.signal },
      ).then(
        ({ items, total }) => {
          if (!controller.signal.aborted)
            answer = { question: asked, items, total };
        },
        (failure: unknown) => {
          if (!controller.signal.aborted) error = errorMessage(failure);
        },
      );
    }, PAUSE_MS);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  });

  const answered = $derived(answer?.question === question ? answer : null);
  const found = $derived(
    !wanted
      ? []
      : asks
        ? heardRadios(answered?.items ?? [], data, heard)
        : foundRadios(data)
            .filter((node) => matchesRadio(node, text))
            .sort(byRecency),
  );
  /** Radios that match but were not read, so nobody knows whether they were heard. */
  const unread = $derived(
    asks && heard > 0 && (answered?.total ?? 0) > HEARD_LIMIT,
  );
  const total = $derived(
    asks && !heard ? (answered?.total ?? 0) : found.length,
  );
  /** Filters leave radios out of the list. */
  const where = $derived(mesh.activeFilterCount ? " in this list" : "");
</script>

<div class="ui-field radio-field">
  <label for={id}>Find a radio</label>
  <input
    {id}
    type="search"
    autocomplete="off"
    maxlength="120"
    bind:value={text}
  />
</div>
<p class="metadata radio-search-result" role="status">
  {#if wanted}
    {asks && !answered
      ? error
        ? ""
        : "Searching…"
      : unread
        ? "Many radios have this name or ID. Type more to find one."
        : total > LIMIT
          ? `${total.toLocaleString("en-US")} radios${where} match. ${asks ? `Type more to find one. These are ${LIMIT} of them.` : `These are the most recent ${LIMIT}.`}`
          : total
            ? `${total} ${total === 1 ? "radio" : "radios"}${where} ${total === 1 ? "matches" : "match"}.`
            : `No radio${where} has this name or ID.`}
  {/if}
</p>
{#if error}<p class="field-error" role="alert">{error}</p>{/if}
{#if found.length}
  <ul class="radio-rows" aria-label="Radios that match">
    {#each found.slice(0, LIMIT) as node (node.id)}<RadioRow
        {node}
        look={mesh.looks.get(node.id)}
        now={data.reference_time}
        {frozen}
        onselect={(target) => mesh.select("node", target, node)}
      />{/each}
  </ul>
{/if}
