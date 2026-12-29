<script lang="ts">
  import { mayHaveArrived } from "../../shared/api";
  import { elementById, keepFocus } from "../../shared/focus";
  import { type Conversation, messagesApi } from "../../shared/messages-api";
  import Advanced from "../../ui/Advanced.svelte";
  import Button from "../../ui/Button.svelte";
  import ConfirmDialog from "../../ui/ConfirmDialog.svelte";
  import { conversationTitle } from "./labels";

  let {
    conversation,
    asking = $bindable(),
    onchanged,
    onfailed,
  }: {
    conversation: Conversation;
    /** The question on the screen. The notice above the messages also asks one. */
    asking: "store" | "delete" | null;
    /** Gets the changed conversation, or null when its text was deleted. */
    onchanged: (conversation: Conversation | null) => void;
    onfailed: (failure: unknown) => string;
  } = $props();

  const id = $props.id();
  let pending = $state(false);
  let error = $state("");
  let status = $state("");
  let deleteKey = "";
  /** The last change without an answer. Its repetition is the same request. */
  let unanswered: { enabled: boolean; revision: number; key: string } | null =
    null;
  let summary = $state<HTMLElement>();
  const name = $derived(conversationTitle(conversation));

  function ask(what: "store" | "delete"): void {
    if (what === "delete") deleteKey = crypto.randomUUID();
    error = status = "";
    asking = what;
  }

  function close(): void {
    error = "";
    asking = null;
  }

  async function store(enabled: boolean): Promise<void> {
    if (pending) return;
    pending = true;
    error = status = "";
    const request =
      unanswered?.enabled === enabled
        ? unanswered
        : {
            enabled,
            revision: conversation.revision,
            key: crypto.randomUUID(),
          };
    unanswered = null;
    try {
      const next = await messagesApi.storeChannel(
        conversation.id,
        request.revision,
        enabled,
        request.key,
      );
      asking = null;
      status = enabled
        ? "New messages are saved for 30 days."
        : "New messages are not saved. Earlier ones stay until they expire or are deleted.";
      onchanged(next);
    } catch (failure) {
      if (mayHaveArrived(failure)) unanswered = request;
      error = onfailed(failure);
    } finally {
      pending = false;
    }
  }

  async function remove(): Promise<void> {
    if (pending) return;
    pending = true;
    error = "";
    try {
      await messagesApi.deleteConversation(conversation.id, deleteKey);
      asking = null;
      status = "The messages of this conversation were deleted.";
      onchanged(null);
    } catch (failure) {
      error = onfailed(failure);
    } finally {
      pending = false;
    }
  }
</script>

<Advanced label="Advanced: saving and deleting messages" bind:summary>
  <p>
    {#if conversation.kind === "direct"}
      The Messages page sets whether BunnyUI saves direct messages.
    {:else if conversation.stores_text}
      BunnyUI saves the messages of this channel for 30 days.
    {:else}
      BunnyUI does not save the messages of this channel.
    {/if}
  </p>
  {#if conversation.kind === "channel"}
    <div class="actions">
      {#if conversation.stores_text}<Button
          id={`${id}-store`}
          {pending}
          onclick={() =>
            void keepFocus(() => store(false), [elementById(`${id}-store`)])}
        >
          Stop saving messages
        </Button>{:else}<Button
          id={`${id}-store`}
          {pending}
          onclick={() => ask("store")}
        >
          Save messages
        </Button>{/if}
    </div>
  {/if}
  <div class="actions">
    <Button variant="danger" disabled={pending} onclick={() => ask("delete")}>
      Delete all messages here
    </Button>
  </div>
  <p class="field-error" role="alert">{asking ? "" : error}</p>
  <p class="action-status" role="status">{status}</p>
</Advanced>
<ConfirmDialog
  open={asking === "store"}
  title="Save the messages of this channel?"
  description="BunnyUI then saves what every person writes on this channel for 30 days. Everyone who can read messages here sees it."
  action="Save messages"
  variant="primary"
  {pending}
  {error}
  focusFallback={() => summary}
  onconfirm={() => void store(true)}
  oncancel={close}
>
  <p>Channel: <bdi>{name}</bdi>. The text also becomes part of new backups.</p>
</ConfirmDialog>
<ConfirmDialog
  open={asking === "delete"}
  title="Delete all messages here?"
  description="What people wrote here is deleted for everyone who uses BunnyUI, and stays deleted if a copy arrives later. Who sent a message, when, and how it was received stay for up to 90 days."
  action="Delete messages"
  pendingLabel="Deleting…"
  {pending}
  {error}
  focusFallback={() => summary}
  onconfirm={() => void remove()}
  oncancel={close}
>
  <p>
    Conversation: <bdi>{name}</bdi>. Existing backups still contain them until
    the backups expire.
  </p>
</ConfirmDialog>
