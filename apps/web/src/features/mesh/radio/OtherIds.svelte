<script lang="ts">
  import { onMount, tick } from "svelte";
  import { pageHeading, restoreLostFocus } from "../../../shared/focus";
  import { dateTime } from "../../../shared/format";
  import {
    identityApi,
    type IdentityLinkCandidate,
    type IdentityLinkView,
  } from "../../../shared/identity-api";
  import { onRefreshRequested } from "../../../shared/pending-refresh";
  import Advanced from "../../../ui/Advanced.svelte";
  import Button from "../../../ui/Button.svelte";
  import Field from "../../../ui/Field.svelte";
  import type { IdentityLinkDecision } from "../identity-link-draft";
  import { viewBlock } from "../review-actions";
  import { PageRead, Review } from "./page-state.svelte";
  import type { RadioToolProps } from "./tools";
  import ReviewDialog from "./ReviewDialog.svelte";

  /** The service takes this many IDs in one group, with this radio. */
  const MAX_OTHERS = 31;

  let { mesh, data, node, canManage, onexpired }: RadioToolProps = $props();

  const id = $props.id();
  let active = $state.raw<IdentityLinkView | null>(null);
  let earlier = $state.raw<IdentityLinkView[]>([]);
  let earlierAfter = $state<string | null>(null);
  let found = $state.raw<IdentityLinkCandidate[]>([]);
  let foundAfter = $state<string | null>(null);
  /** What the shown radios were searched with. */
  let searched = $state<string | null>(null);
  let loaded = $state(false);
  let status = $state("");
  let choiceError = $state("");
  let advanced = $state(false);
  let input = $state<HTMLInputElement>();
  const read = new PageRead(() => onexpired());
  const search = new PageRead(() => onexpired());
  const history = new PageRead(() => onexpired());
  const review = new Review<IdentityLinkDecision>(
    () => mesh.linkDraft,
    () => onexpired(),
  );
  const chosen = $derived(mesh.linkDraft.selected);
  const intent = $derived(review.current);
  const blocked = $derived(
    canManage
      ? viewBlock(mesh.paused, mesh.outside, "change the links")
      : "Only an administrator can link IDs.",
  );
  const fixed = $derived(
    blocked !== "" || read.loading || review.current !== null,
  );
  /** A chosen radio stays in the list when the next search does not find it. */
  const choices = $derived([
    ...chosen.filter(
      (item) => !found.some((other) => other.node_id === item.node_id),
    ),
    ...found,
  ]);

  const nativeId = (item: IdentityLinkCandidate): string =>
    item.native_id ?? item.node_id;
  function memberName(member: string): string {
    const known = data.nodes.find((item) => item.id === member);
    return known ? `${known.name} (${known.native_id ?? member})` : member;
  }

  const reload = (quiet = false): Promise<void> =>
    read.run(async (signal) => {
      const [current, previous] = await Promise.all([
        identityApi.links(node.id, undefined, signal, true),
        identityApi.links(node.id, undefined, signal, false),
      ]);
      if (signal.aborted) return;
      active = current.groups[0] ?? null;
      earlier = previous.groups;
      earlierAfter = previous.next_after;
      loaded = true;
    }, quiet);

  const readEarlier = (): Promise<void> =>
    history.run(async (signal) => {
      const page = await identityApi.links(
        node.id,
        earlierAfter ?? undefined,
        signal,
        false,
      );
      if (signal.aborted) return;
      earlier = [...earlier, ...page.groups];
      earlierAfter = page.next_after;
    });

  onMount(() => {
    void reload();
    return onRefreshRequested(() => {
      if (!review.saving) void reload(true);
    });
  });

  async function find(more = false): Promise<void> {
    if (fixed) return;
    const text = more ? (searched ?? "") : mesh.linkDraft.search.trim();
    if (!more) {
      found = [];
      foundAfter = null;
      searched = null;
    }
    choiceError = "";
    await search.run(async (signal) => {
      const page = await identityApi.candidates(
        node.id,
        text,
        more ? (foundAfter ?? undefined) : undefined,
        signal,
      );
      if (signal.aborted) return;
      found = more ? [...found, ...page.candidates] : page.candidates;
      foundAfter = page.next_after;
      searched = text;
    });
  }

  async function choose(
    item: IdentityLinkCandidate,
    event: Event & { currentTarget: HTMLInputElement },
  ): Promise<void> {
    const box = event.currentTarget;
    const others = chosen.filter((other) => other.node_id !== item.node_id);
    const full = box.checked && others.length >= MAX_OTHERS;
    choiceError = full ? `You can link up to ${MAX_OTHERS} previous IDs.` : "";
    if (full) {
      box.checked = false;
      return;
    }
    mesh.linkDraft.selected = box.checked ? [...others, item] : others;
    // A row that no search result holds goes away with its choice.
    await tick();
    restoreLostFocus([() => input, pageHeading]);
  }

  function prepareLink(): void {
    if (fixed || active) return;
    if (!chosen.length) {
      choiceError = "Find the other ID first, and choose it.";
      input?.focus();
      return;
    }
    status = "";
    review.start({
      kind: "link",
      members: [node.id, ...chosen.map((item) => item.node_id)].sort(),
      labels: chosen.map((item) => `${item.name} (${nativeId(item)})`),
      key: crypto.randomUUID(),
      attempted: false,
    });
  }

  function prepareUnlink(): void {
    if (fixed || !active) return;
    status = "";
    review.start({
      kind: "unlink",
      groupId: active.id,
      revision: active.revision,
      key: crypto.randomUUID(),
      attempted: false,
    });
  }

  async function confirm(): Promise<void> {
    read.stop();
    search.stop();
    const settled = await review.confirm(async (change, signal) => {
      const result =
        change.kind === "link"
          ? await identityApi.link(change.members, change.key, signal)
          : await identityApi.unlink(
              change.groupId,
              change.revision,
              change.key,
              signal,
            );
      active = result.active ? result : null;
      mesh.linkDraft.selected = [];
      found = [];
      foundAfter = null;
      searched = null;
      status = result.active
        ? "BunnyUI shows these IDs together now."
        : "These IDs are separate again.";
    });
    if (settled === null) return;
    if (settled) void mesh.reload();
    void reload(true);
  }
</script>

<p class="metadata">
  A radio can come back with a new ID, for example after a reset. Link the IDs
  to see their history together.
</p>
<p class="action-status" role="status">
  {read.loading ? "Loading the links…" : status}
</p>
{#if read.error}
  <p class="field-error" role="alert">{read.error}</p>
  <p><Button onclick={() => void reload()}>Try again</Button></p>
{/if}
{#if loaded}
  {#if active}
    <section>
      <h2>Linked IDs</h2>
      <ul class="plain-rows">
        {#each active.members as member (member)}<li>
            <bdi>{memberName(member)}</bdi>
          </li>{/each}
      </ul>
      {#if canManage}<Button
          data-review-trigger="unlink"
          disabled={fixed}
          onclick={prepareUnlink}
        >
          Unlink these IDs
        </Button>{/if}
    </section>
  {:else}
    <p>This radio has no linked IDs.</p>
    {#if canManage}
      <form
        class="page-parts page-column"
        onsubmit={(event) => {
          event.preventDefault();
          void find();
        }}
      >
        <Field
          id={`${id}-search`}
          label="Find the other ID"
          type="search"
          bind:value={mesh.linkDraft.search}
          bind:inputElement={input}
          maxlength={120}
          autocomplete="off"
          hint="Enter a name or an ID from the same mesh."
          disabled={fixed}
          error={choiceError || search.error}
        />
        <div class="actions">
          <Button type="submit" pending={search.loading} disabled={fixed}>
            Search
          </Button>
        </div>
        <p role="status" class="action-status">
          {search.loading
            ? "Searching…"
            : searched !== null && !found.length
              ? "No radio in this mesh matches."
              : ""}
        </p>
      </form>
      {#if choices.length}
        <fieldset class="choice-group" disabled={fixed}>
          <legend>Radios to link with this one</legend>
          {#each choices as item (item.node_id)}
            <label>
              <input
                type="checkbox"
                checked={chosen.some((other) => other.node_id === item.node_id)}
                onchange={(event) => void choose(item, event)}
              />
              <span>
                <bdi>{item.name}</bdi>
                <span class="metadata">
                  {nativeId(item)}{item.watched ? ", watched" : ""}
                </span>
              </span>
            </label>
          {/each}
        </fieldset>
        {#if foundAfter}<div class="actions">
            <Button
              pending={search.loading}
              disabled={fixed}
              onclick={() => void find(true)}
            >
              Show more radios
            </Button>
          </div>{/if}
        <div class="actions">
          <Button
            variant="primary"
            data-review-trigger="link"
            disabled={fixed}
            onclick={prepareLink}
          >
            Link them
          </Button>
        </div>
      {/if}
    {/if}
  {/if}
  {#if blocked}<p class="metadata">{blocked}</p>{/if}
{/if}
<ReviewDialog
  {review}
  title={intent?.kind === "unlink" ? "Unlink these IDs?" : "Link these IDs?"}
  description={intent?.kind === "link"
    ? `BunnyUI then shows the history of ${node.name} (${node.native_id ?? node.id}) and ${intent.labels.join(", ")} together. Each ID keeps its own watch, rules, and messages. You can undo this.`
    : "Each ID then shows only its own history. Nothing is deleted, and the radios do not change."}
  action={intent?.kind === "unlink" ? "Unlink the IDs" : "Link the IDs"}
  opener={intent?.kind ?? ""}
  {blocked}
  loading={read.loading}
  onconfirm={() => void confirm()}
/>
{#if loaded && earlier.length}
  <Advanced label="Links that were undone" bind:open={advanced}>
    {#if advanced}
      {#each earlier as group (group.id)}
        <section>
          <h2>Unlinked {dateTime(group.updated_at)}</h2>
          <ul class="plain-rows">
            {#each group.members as member (member)}<li>
                <bdi>{memberName(member)}</bdi>
              </li>{/each}
          </ul>
        </section>
      {/each}
      {#if earlierAfter}<Button
          pending={history.loading}
          onclick={() => void readEarlier()}
        >
          Show more earlier links
        </Button>{/if}
      <p class="field-error" role="alert">{history.error}</p>
    {/if}
  </Advanced>
{/if}
