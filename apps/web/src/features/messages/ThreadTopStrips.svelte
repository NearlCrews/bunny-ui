<script lang="ts">
  import { tick, untrack } from "svelte";
  import { pluralize } from "../../shared/format";
  import Button from "../../ui/Button.svelte";
  import { findExchanges, openingWords } from "./chains";
  import { nodeName, textLabel } from "./labels";
  import { namedText, useNames } from "./mentions";
  import type { SearchBridge, ThreadStore } from "./thread-store-types";
  import { useThreadView } from "./thread-view.svelte";

  let {
    store,
    searchBridge,
  }: {
    store: ThreadStore;
    searchBridge?: SearchBridge;
  } = $props();

  const threadView = useThreadView();
  const names = useNames();
  let handledJump = 0;

  const exchange = $derived(
    findExchanges(store.shown).get(threadView?.activeChainId ?? ""),
  );
  const first = $derived(
    exchange?.find((message) => message.id === threadView?.activeChainId),
  );

  $effect(() => {
    if (threadView?.activeChainId && !exchange) threadView.setChain(null);
  });

  $effect(() => {
    const target = searchBridge?.jumpTarget;
    const currentId = store.conversation?.id;
    if (!target || !currentId || target.conversationId !== currentId) return;
    if (target.nonce === handledJump) return;
    handledJump = target.nonce;
    untrack(() => {
      threadView?.setChain(null);
      searchBridge?.clearJump?.(target.nonce);
      void store.jumpTo(target.messageId).then((ok) => {
        if (
          ok &&
          searchBridge?.matchLabel &&
          searchBridge.selectedMessageId === target.messageId
        ) {
          store.setStatus(`${searchBridge.matchLabel}.`);
        }
      });
    });
  });

  /** Go back to the whole conversation, at the button that opened the exchange. */
  async function showAll(): Promise<void> {
    const id = threadView?.activeChainId;
    threadView?.setChain(null);
    store.setStatus("Showing all messages.");
    await tick();
    store.noteMoved();
    const opener = document.getElementById(`replies-${id}`);
    opener?.scrollIntoView({ block: "center" });
    opener?.focus({ preventScroll: true });
  }

  function pressKey(event: KeyboardEvent): void {
    // A field, a menu, or a dialog takes Escape first.
    if (
      event.key !== "Escape" ||
      event.defaultPrevented ||
      !exchange ||
      document.querySelector("dialog[open]") ||
      (event.target instanceof Element &&
        event.target.closest("input, textarea, select"))
    )
      return;
    event.preventDefault();
    void showAll();
  }

  async function returnToReply(): Promise<void> {
    const target = threadView?.returnFromId;
    if (!target || !threadView) return;
    threadView.clearReturn();
    const ok = await store.jumpTo(target);
    if (ok) store.setStatus("Returned to reply.");
  }
</script>

<svelte:document onkeydown={pressKey} />

{#if searchBridge?.active || exchange || threadView?.returnFromId}
  <div class="thread-top-strips">
    {#if searchBridge?.active}
      <div class="thread-strip search-match-bar">
        <p class="search-match-label">{searchBridge.matchLabel}</p>
        <div class="search-match-actions">
          <Button
            variant="quiet"
            disabled={!searchBridge.canStepPrev}
            onclick={() => searchBridge.stepPrev()}
          >
            Prev
          </Button>
          <Button
            variant="quiet"
            disabled={!searchBridge.canStepNext}
            onclick={() => searchBridge.stepNext()}
          >
            Next
          </Button>
        </div>
      </div>
    {/if}

    {#if exchange && first}
      <div class="thread-strip chain-banner">
        <div>
          <p class="chain-banner-title">
            <bdi>
              {nodeName(first.sender)}: {openingWords(
                namedText(first.text ?? textLabel(first), names()),
              )}
            </bdi>
            ({pluralize(exchange.length, "message")})
          </p>
          {#if store.state?.before || store.state?.after}
            <p class="metadata">Only loaded messages are shown.</p>
          {/if}
        </div>
        <Button id="messages-show-all" variant="quiet" onclick={showAll}>
          Show all
        </Button>
      </div>
    {/if}

    {#if threadView?.returnFromId}
      <div class="thread-strip return-bar">
        <p class="return-bar-text">
          Showing the answered message in its original place.
        </p>
        <Button variant="quiet" onclick={() => void returnToReply()}>
          Return to reply
        </Button>
      </div>
    {/if}
  </div>
{/if}
