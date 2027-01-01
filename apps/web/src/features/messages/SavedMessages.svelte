<script lang="ts">
  import {
    ApiError,
    errorMessage,
    isUnauthorized,
    mayHaveArrived,
  } from "../../shared/api";
  import {
    type MessageRetention,
    messagesApi,
  } from "../../shared/messages-api";
  import { pageHeading } from "../../shared/focus";
  import Button from "../../ui/Button.svelte";
  import ConfirmDialog from "../../ui/ConfirmDialog.svelte";

  let { onexpired }: { onexpired: () => void } = $props();

  const id = $props.id();
  const choices = [7, 14, 30, 60, 90];
  let current = $state<MessageRetention>();
  let selected = $state<number>();
  let reload = $state(0);
  let loading = $state(true);
  let pending = $state(false);
  let confirming = $state(false);
  let error = $state("");
  let failedToLoad = $state(false);
  let stale = $state(false);
  let status = $state("");
  let select = $state<HTMLSelectElement>();
  let unanswered: { days: number; revision: number; key: string } | undefined;
  const options = $derived(
    current && !choices.includes(current.days)
      ? [...choices, current.days].sort((a, b) => a - b)
      : choices,
  );

  const daysLabel = (days: number): string =>
    days === 1 ? "1 day" : `${days} days`;

  async function load(signal: AbortSignal): Promise<void> {
    loading = true;
    failedToLoad = false;
    try {
      const next = await messagesApi.retention(signal);
      if (signal.aborted) return;
      current = next;
      selected = next.days;
      stale = false;
      error = "";
    } catch (failure) {
      if (signal.aborted) return;
      failedToLoad = true;
      if (isUnauthorized(failure)) onexpired();
      else error = errorMessage(failure);
    } finally {
      if (!signal.aborted) loading = false;
    }
  }

  $effect(() => {
    reload;
    const controller = new AbortController();
    void load(controller.signal);
    return () => controller.abort();
  });

  function cancel(): void {
    confirming = false;
    selected = current?.days;
    if (stale) reload += 1;
    else error = "";
  }

  async function save(): Promise<void> {
    if (!current?.can_edit || selected === undefined || stale || pending)
      return;
    const { revision } = current;
    const request =
      unanswered?.days === selected && unanswered.revision === revision
        ? unanswered
        : { days: selected, revision, key: crypto.randomUUID() };
    unanswered = undefined;
    pending = true;
    error = status = "";
    try {
      current = await messagesApi.storeRetention(
        request.days,
        request.revision,
        request.key,
      );
      selected = current.days;
      confirming = false;
      status = `Message text is kept for ${daysLabel(current.days)}.`;
    } catch (failure) {
      if (mayHaveArrived(failure)) unanswered = request;
      if (isUnauthorized(failure)) onexpired();
      else error = errorMessage(failure);
      stale =
        failure instanceof ApiError && failure.code === "revision_conflict";
    } finally {
      pending = false;
    }
  }
</script>

<div class="page-column">
  <h1 id="page-heading" tabindex="-1">Saved messages</h1>
  <p>
    BunnyUI saves the text of messages on your channels, and of direct messages
    to and from your radios. You can turn saving off for each channel.
  </p>
  {#if loading}
    <p class="action-status" role="status">Loading…</p>
  {:else if current}
    {#if current.can_edit}
      <form
        class="page-column"
        onsubmit={(event) => {
          event.preventDefault();
          if (selected === undefined || selected === current?.days) return;
          if (current && selected < current.days) {
            error = status = "";
            confirming = true;
          } else void save();
        }}
      >
        <div class="ui-field">
          <label for={`${id}-days`}>Keep message text for</label>
          <select
            id={`${id}-days`}
            bind:this={select}
            bind:value={selected}
            disabled={pending || stale}
          >
            {#each options as days (days)}
              <option value={days}>{daysLabel(days)}</option>
            {/each}
          </select>
        </div>
        <Button
          type="submit"
          variant="primary"
          {pending}
          disabled={stale || selected === current.days}
        >
          {pending ? "Saving…" : "Save"}
        </Button>
      </form>
    {:else}
      <p>Message text is kept for {daysLabel(current.days)}.</p>
    {/if}
  {/if}
  <p class="field-error" role="alert">{confirming ? "" : error}</p>
  {#if !confirming && (failedToLoad || stale)}
    <Button onclick={() => (reload += 1)}>Reload</Button>
  {/if}
  <p class="action-status" role="status">{status}</p>
</div>

<ConfirmDialog
  open={confirming}
  title="Delete older message text?"
  description={`BunnyUI then keeps the text of messages for ${daysLabel(selected ?? 1)}, and deletes the text of older ones. This cannot be undone.`}
  action="Delete older text"
  pendingLabel="Saving…"
  {pending}
  {error}
  canConfirm={!stale}
  focusTarget={() => select}
  focusFallback={pageHeading}
  onconfirm={() => void save()}
  oncancel={cancel}
>
  <p>Existing backups may still contain the text.</p>
</ConfirmDialog>
