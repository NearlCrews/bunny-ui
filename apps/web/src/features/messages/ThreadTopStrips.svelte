<script lang="ts">
  import { tick, untrack } from "svelte";
  import { pluralize } from "../../shared/format";
  import Button from "../../ui/Button.svelte";
  import { indexChains, type ReplyChain } from "./chains";
  import { onEscape } from "./labels";
  import MessageIcon from "./MessageIcon.svelte";
  import type { SearchBridge, ThreadStore } from "./thread-store-types";
  import { useThreadView } from "./thread-view.svelte";

  let {
    store,
    searchBridge,
  }: {
    store: ThreadStore;
    searchBridge?: SearchBridge;
  } = $props();

  const menuId = $props.id();
  const threadView = useThreadView();
  let menuOpen = $state(false);
  let menuWrap = $state<HTMLDivElement>();
  let toggleBtn = $state<HTMLButtonElement>();
  let handledJump = 0;

  const chainIndex = $derived(indexChains(store.shown));
  const chains = $derived(chainIndex.chains);
  const busiest = $derived(chains[0] ?? null);
  const activeChain = $derived(
    threadView?.activeChainId
      ? (chainIndex.byRoot.get(threadView.activeChainId) ?? null)
      : null,
  );
  const partialHistory = $derived(
    Boolean(store.state?.before || store.state?.after),
  );
  const showBackToResults = $derived(
    Boolean(searchBridge?.openedFromSearch && !searchBridge?.paneVisible),
  );

  $effect(() => {
    if (threadView?.activeChainId && !activeChain) {
      threadView.setChain(null);
    }
  });

  $effect(() => {
    const shown = store.shown;
    untrack(() => searchBridge?.pruneDeleted?.(shown));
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
        if (ok && searchBridge?.matchLabel) {
          store.setStatus(`${searchBridge.matchLabel}.`);
        }
      });
    });
  });

  $effect(() => {
    if (!menuOpen) return;
    const onPointerDown = (event: PointerEvent): void => {
      if (
        menuWrap &&
        event.target instanceof Node &&
        !menuWrap.contains(event.target)
      ) {
        menuOpen = false;
      }
    };
    const onKeyDown = onEscape(() => closeMenu(true));
    document.addEventListener("pointerdown", onPointerDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("pointerdown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  });

  function closeMenu(refocus = false): void {
    menuOpen = false;
    if (refocus) void tick().then(() => toggleBtn?.focus());
  }

  function selectChain(chain: ReplyChain): void {
    if (!threadView) return;
    threadView.setChain(chain.rootId);
    menuOpen = false;
    store.setStatus(`Following reply chain: ${chain.label}.`);
    void tick().then(() => {
      document.getElementById("messages-chain-show-all")?.focus();
    });
  }

  function showAll(focusToggle = false): void {
    if (!threadView) return;
    const lastMessageId = activeChain?.messages.at(-1)?.id ?? null;
    threadView.setChain(null);
    menuOpen = false;
    store.setStatus("Showing all messages.");
    void tick().then(() => {
      if (lastMessageId) {
        const element = document.getElementById(`msg-${lastMessageId}`);
        if (element) {
          store.noteMoved();
          element.scrollIntoView({ behavior: "auto", block: "center" });
        }
      }
      if (focusToggle) toggleBtn?.focus({ preventScroll: true });
    });
  }

  async function returnToReply(): Promise<void> {
    const target = threadView?.returnFromId;
    if (!target || !threadView) return;
    threadView.clearReturn();
    const ok = await store.jumpTo(target);
    if (ok) store.setStatus("Returned to reply.");
  }
</script>

{#if searchBridge || chains.length > 0 || threadView?.returnFromId}
  <div class="thread-top-strips">
    {#if searchBridge}
      <div class="thread-search-actions">
        {#if showBackToResults}
          <Button variant="quiet" onclick={() => searchBridge.backToResults()}>
            Back to results
          </Button>
        {/if}
        <Button variant="quiet" onclick={() => searchBridge.openInThread()}>
          <MessageIcon name="search" size="small" />
          Search this conversation
        </Button>
      </div>

      {#if searchBridge.active}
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
        {#if store.state?.after}
          <div class="thread-strip">
            <p class="return-bar-text">
              Showing messages before and after this match.
            </p>
            <Button variant="quiet" onclick={() => void store.follow()}>
              Jump to newest
            </Button>
          </div>
        {/if}
      {/if}
    {/if}

    {#if chains.length > 0 && threadView}
      <div bind:this={menuWrap} class="chain-bar-wrap">
        <div class="chain-bar" role="group" aria-label="Reply chains">
          <button
            type="button"
            class={["chain-pill", { "is-active": !activeChain }]}
            aria-pressed={!activeChain}
            onclick={() => showAll()}
          >
            All ({store.shown.length})
          </button>

          {#if busiest}
            <button
              type="button"
              class={[
                "chain-pill chain-pill-quick",
                { "is-active": activeChain?.rootId === busiest.rootId },
              ]}
              aria-pressed={activeChain?.rootId === busiest.rootId}
              onclick={() =>
                activeChain?.rootId === busiest.rootId
                  ? showAll()
                  : selectChain(busiest)}
            >
              <MessageIcon name="reply" size="small" />
              <span class="chain-pill-label"><bdi>{busiest.label}</bdi></span>
              <span>({busiest.messages.length})</span>
            </button>
          {/if}

          <button
            bind:this={toggleBtn}
            id="messages-chains-toggle"
            type="button"
            class={["chain-pill", { "is-active": menuOpen }]}
            aria-expanded={menuOpen}
            aria-controls={`${menuId}-menu`}
            onclick={() => (menuOpen = !menuOpen)}
          >
            <MessageIcon name="reply" size="small" />
            <span>Reply chains ({chains.length})</span>
          </button>
        </div>

        {#if menuOpen}
          <div id={`${menuId}-menu`} class="chain-menu" data-floating-layer>
            <ul class="chain-menu-list">
              {#each chains as chain (chain.rootId)}
                <li>
                  <button
                    type="button"
                    class={[
                      "chain-menu-item",
                      { "is-active": activeChain?.rootId === chain.rootId },
                    ]}
                    aria-current={activeChain?.rootId === chain.rootId
                      ? "true"
                      : undefined}
                    onclick={() => selectChain(chain)}
                  >
                    <MessageIcon name="reply" size="small" />
                    <span class="chain-menu-label">
                      <bdi>{chain.label}</bdi>
                    </span>
                    <span class="metadata">({chain.messages.length})</span>
                  </button>
                </li>
              {/each}
            </ul>
            <p class="metadata chain-menu-note">
              Linked by single Meshtastic reply IDs.{partialHistory
                ? " Showing chains in loaded messages."
                : ""}
            </p>
          </div>
        {/if}
      </div>
    {/if}

    {#if activeChain}
      <div class="thread-strip chain-banner">
        <div class="chain-banner-text">
          <p class="chain-banner-title">
            <bdi>{activeChain.label}</bdi>
            ({pluralize(activeChain.messages.length, "message")})
          </p>
          <p class="metadata chain-banner-note">
            Linked by single Meshtastic reply IDs. Full channel order is
            unchanged.{partialHistory
              ? " Showing chains in loaded messages."
              : ""}
          </p>
        </div>
        <Button
          id="messages-chain-show-all"
          variant="quiet"
          onclick={() => showAll(true)}
        >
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
