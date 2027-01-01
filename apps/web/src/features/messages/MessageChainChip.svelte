<script lang="ts">
  import { tick } from "svelte";
  import { pluralize } from "../../shared/format";
  import type { Message } from "../../shared/messages-api";
  import { indexChains } from "./chains";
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
  const chain = $derived(
    store ? indexChains(store.shown).byAnchor.get(message.id) : undefined,
  );
  const visible = $derived(
    Boolean(chain && threadView && threadView.activeChainId !== chain.rootId),
  );

  function follow(): void {
    if (!chain || !threadView || !store) return;
    threadView.setChain(chain.rootId);
    store.setStatus(`Following reply chain: ${chain.label}.`);
    void tick().then(() => {
      document.getElementById("messages-chain-show-all")?.focus();
    });
  }
</script>

{#if visible && chain}
  <button type="button" class="chain-link-btn" onclick={follow}>
    <MessageIcon name="reply" size="small" />
    <span>Follow {pluralize(chain.replyCount, "reply", "replies")}</span>
  </button>
{/if}
