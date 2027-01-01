<script lang="ts">
  import { tick } from "svelte";
  import { pluralize } from "../../shared/format";
  import type { Message } from "../../shared/messages-api";
  import { findExchanges } from "./chains";
  import MessageIcon from "./MessageIcon.svelte";
  import type { ThreadStore } from "./thread-store-types";
  import { useThreadView } from "./thread-view.svelte";

  let {
    message,
    store,
  }: {
    message: Message;
    store?: ThreadStore;
  } = $props();

  const threadView = useThreadView();
  const replies = $derived(
    store && !threadView?.activeChainId
      ? (findExchanges(store.shown).get(message.id)?.length ?? 1) - 1
      : 0,
  );

  function show(): void {
    threadView?.setChain(message.id);
    store?.setStatus("Showing only this exchange.");
    void tick().then(() =>
      document.getElementById("messages-show-all")?.focus(),
    );
  }
</script>

{#if replies}
  <button
    id={`replies-${message.id}`}
    type="button"
    class="chain-link-btn"
    onclick={show}
  >
    <MessageIcon name="reply" size="small" />
    {pluralize(replies, "reply", "replies")}
  </button>
{/if}
