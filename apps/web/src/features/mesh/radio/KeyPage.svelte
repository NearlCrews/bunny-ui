<script lang="ts">
  import { onMount } from "svelte";
  import { dateTime } from "../../../shared/format";
  import { identityStateLabel } from "../../../shared/record-labels";
  import {
    identityApi,
    type IdentityKeyView,
  } from "../../../shared/identity-api";
  import { onRefreshRequested } from "../../../shared/pending-refresh";
  import Advanced from "../../../ui/Advanced.svelte";
  import Button from "../../../ui/Button.svelte";
  import FactGrid from "../../../ui/FactGrid.svelte";
  import { viewBlock } from "../review-actions";
  import { keyWords, publicKey } from "./key-words";
  import { PageRead, readOrNull, Review } from "./page-state.svelte";
  import type { RadioToolProps } from "./tools";
  import ReviewDialog from "./ReviewDialog.svelte";

  let { mesh, node, canManage, onexpired }: RadioToolProps = $props();

  const id = $props.id();
  let view = $state.raw<IdentityKeyView | null>(null);
  let loaded = $state(false);
  let status = $state("");
  let fieldError = $state("");
  let advanced = $state(false);
  let input = $state<HTMLTextAreaElement>();
  /** Names the button that opened the dialog. */
  let opener = $state("typed");
  const read = new PageRead(() => onexpired());
  const review = new Review<NonNullable<typeof mesh.identityDraft.review>>(
    () => mesh.identityDraft,
    () => onexpired(),
  );
  const blocked = $derived(
    canManage
      ? viewBlock(mesh.paused, mesh.outside, "choose a key")
      : "Only an administrator can choose the key to trust.",
  );
  const fixed = $derived(
    blocked !== "" || read.loading || review.current !== null,
  );

  const reload = (quiet = false): Promise<void> =>
    read.run(async (signal) => {
      const result = await readOrNull(identityApi.key(node.id, signal));
      if (signal.aborted) return;
      view = result;
      loaded = true;
    }, quiet);

  onMount(() => {
    void reload();
    return onRefreshRequested(() => {
      if (!review.saving) void reload(true);
    });
  });

  function choose(key: string, from: string): void {
    if (fixed || !view) return;
    status = "";
    opener = from;
    review.start({
      body: { revision: view.revision, public_key: key },
      key: crypto.randomUUID(),
      attempted: false,
    });
  }

  function chooseTyped(): void {
    const key = publicKey(mesh.identityDraft.value);
    fieldError = key
      ? ""
      : "This is not a public key. It has 44 characters and ends with =.";
    if (key) choose(key, "typed");
    else input?.focus();
  }

  async function confirm(): Promise<void> {
    read.stop();
    const settled = await review.confirm(async (change, signal) => {
      view = await identityApi.pin(node.id, change.body, change.key, signal);
    });
    if (settled) status = "BunnyUI trusts this key now.";
    else if (settled === false) void reload(true);
  }
</script>

{#snippet keyBlock(title: string, key: string, label: string, from: string)}
  <section class="key-block">
    <h2>{title}</h2>
    <p><code>{key}</code></p>
    {#if canManage && label}<Button
        data-review-trigger={from}
        disabled={fixed}
        onclick={() => choose(key, from)}
      >
        {label}
      </Button>{/if}
  </section>
{/snippet}

<p class="metadata">
  A public key proves who sent a direct message. Everybody may know it.
</p>
<p class="action-status" role="status">
  {read.loading ? "Loading the key…" : status}
</p>
{#if read.error}
  <p class="field-error" role="alert">{read.error}</p>
  <p><Button onclick={() => void reload()}>Try again</Button></p>
{/if}
{#if view}
  <p class={{ "radio-look": view.conflict }}>
    {#if view.conflict}<span aria-hidden="true">!</span>{/if}
    {keyWords(view)}
  </p>
  {#if view.conflict && view.conflicting_key}
    <p>
      Ask the owner of the radio which key their app shows, and choose that one.
    </p>
    {#if view.public_key}{@render keyBlock(
        "The current key",
        view.public_key,
        "Keep this key",
        "known",
      )}{/if}
    {@render keyBlock(
      "The other key",
      view.conflicting_key,
      "Trust the other key",
      "other",
    )}
  {:else if view.public_key}
    {@render keyBlock(
      "Its key",
      view.public_key,
      view.trust === "operator_pinned" ? "" : "Trust this key",
      "known",
    )}
  {/if}
  {#if blocked}<p class="metadata">{blocked}</p>{/if}
{:else if loaded && !read.loading && !read.error}
  <p>BunnyUI has not heard a key from this radio.</p>
{/if}
<ReviewDialog
  {review}
  title="Trust this key?"
  description={`BunnyUI then accepts only ${review.current?.body.public_key ?? ""} for ${node.name} (${node.native_id ?? node.id}). Compare it first with the key that the owner of the radio sees in their app. The radio itself does not change.`}
  action="Trust this key"
  {opener}
  {blocked}
  loading={read.loading}
  onconfirm={() => void confirm()}
/>
{#if view}
  <Advanced
    label={canManage
      ? "Advanced: details, and a key by hand"
      : "Advanced key details"}
    bind:open={advanced}
  >
    {#if advanced}
      <FactGrid
        facts={[
          ["Trust", identityStateLabel(view.trust)],
          ["Last change", dateTime(view.updated_at)],
          ...(view.conflicting_key && !view.conflict
            ? [["Another key that was heard", view.conflicting_key] as const]
            : []),
        ]}
      />
      {#if canManage}
        <form
          class="page-parts page-column"
          onsubmit={(event) => {
            event.preventDefault();
            chooseTyped();
          }}
        >
          <div class="ui-field">
            <label for={`${id}-key`}>Enter a public key by hand</label>
            <textarea
              bind:this={input}
              id={`${id}-key`}
              class="key-input"
              bind:value={mesh.identityDraft.value}
              maxlength={64}
              autocomplete="off"
              autocapitalize="off"
              spellcheck="false"
              disabled={fixed}
              aria-invalid={fieldError ? "true" : undefined}
              aria-describedby={`${id}-hint ${id}-error`}></textarea>
            <p class="field-hint" id={`${id}-hint`}>
              44 characters that end with =, from the owner of the radio. Never
              enter a private key here.
            </p>
            <p class="field-error" id={`${id}-error`}>{fieldError}</p>
          </div>
          <div class="actions">
            <Button type="submit" data-review-trigger="typed" disabled={fixed}>
              Trust the key that I entered
            </Button>
          </div>
        </form>
      {/if}
    {/if}
  </Advanced>
{/if}
