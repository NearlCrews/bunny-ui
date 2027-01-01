<script lang="ts">
  import {
    errorMessage,
    isUnauthorized,
    mayHaveArrived,
  } from "../../shared/api";
  import { keepFocus } from "../../shared/focus";
  import { type MessagePolicy, messagesApi } from "../../shared/messages-api";
  import Button from "../../ui/Button.svelte";
  import ConfirmDialog from "../../ui/ConfirmDialog.svelte";
  import LinkRow from "../../ui/LinkRow.svelte";

  let {
    policies,
    onnavigate,
    onchanged,
    onexpired,
  }: {
    policies: readonly MessagePolicy[];
    onnavigate: (event: MouseEvent, path: string) => void;
    /** Runs after every attempt, because a failed one may still have arrived. */
    onchanged: (deleted?: boolean) => void;
    onexpired: () => void;
  } = $props();

  const id = $props.id();
  let pending = $state(false);
  let asking = $state(false);
  let error = $state("");
  let status = $state("");
  let key = "";
  let heading: HTMLElement;
  let unanswered: {
    network: string;
    enabled: boolean;
    revision: number;
    key: string;
  } | null = null;

  async function store(policy: MessagePolicy, enabled: boolean): Promise<void> {
    const network = policy.network_id;
    const request =
      unanswered?.network === network && unanswered.enabled === enabled
        ? unanswered
        : {
            network,
            enabled,
            revision: policy.revision,
            key: crypto.randomUUID(),
          };
    unanswered = null;
    try {
      await messagesApi.storeDirect(
        network,
        request.revision,
        enabled,
        request.key,
      );
    } catch (failure) {
      if (mayHaveArrived(failure)) unanswered = request;
      throw failure;
    }
  }

  async function change(
    work: () => Promise<unknown>,
    done: string,
    deleted = false,
  ): Promise<void> {
    if (pending) return;
    pending = true;
    error = status = "";
    let worked = false;
    try {
      await work();
      worked = true;
      asking = false;
      status = done;
    } catch (failure) {
      if (isUnauthorized(failure)) onexpired();
      else error = errorMessage(failure);
    } finally {
      pending = false;
      onchanged(worked && deleted);
    }
  }
</script>

<ul class="link-rows" aria-label="Message storage">
  <LinkRow
    title="Saved messages"
    detail="How long BunnyUI keeps their text"
    href="/settings/messages"
    {onnavigate}
  />
</ul>
<section class="page-column" aria-labelledby={id}>
  <h2 {id} tabindex="-1" bind:this={heading}>Direct messages and deletion</h2>
  <p class="field-hint">
    Choose whether to save direct messages. Each channel has its own switch, on
    the page of its messages.
  </p>
  {#each policies as policy (policy.network_id)}
    <label class="messages-check">
      <input
        type="checkbox"
        checked={policy.store_direct}
        disabled={pending}
        onchange={(event) => {
          const enabled = event.currentTarget.checked;
          // The answer of the service decides what is shown.
          event.currentTarget.checked = policy.store_direct;
          const done = enabled
            ? "New direct messages are saved."
            : "New direct messages are listed without their text.";
          void keepFocus(() => change(() => store(policy, enabled), done), []);
        }}
      />
      <span>
        Save direct messages
        {#if policies.length > 1}of <bdi>
            {policy.network_name}
          </bdi>{/if}
      </span>
    </label>
  {/each}
  <Button
    variant="danger"
    disabled={pending}
    onclick={() => {
      key = crypto.randomUUID();
      error = status = "";
      asking = true;
    }}
  >
    Delete all messages
  </Button>
  <p class="field-error" role="alert">{asking ? "" : error}</p>
  <p class="action-status" role="status">{status}</p>
</section>
<ConfirmDialog
  open={asking}
  title="Delete all messages?"
  description="What people wrote is deleted in every conversation, and stays deleted if a copy arrives later. Who sent a message, when, and how it was received stay for up to 90 days."
  action="Delete all messages"
  pendingLabel="Deleting…"
  {pending}
  {error}
  focusFallback={() => heading}
  onconfirm={() =>
    void change(
      () => messagesApi.deleteAll(key),
      "All messages were deleted.",
      true,
    )}
  oncancel={() => {
    error = "";
    asking = false;
  }}
>
  <p>Existing backups still contain them until the backups expire.</p>
</ConfirmDialog>
