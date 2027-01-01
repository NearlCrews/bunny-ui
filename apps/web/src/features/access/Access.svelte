<script lang="ts">
  import { onDestroy, untrack } from "svelte";
  import { api, errorMessage, isUnauthorized } from "../../shared/api";
  import {
    keepFocus,
    pageHeading,
    restoreFocusToHeading,
  } from "../../shared/focus";
  import { shortTime } from "../../shared/format";
  import { appendUnique } from "../../shared/pagination";
  import { onRefreshRequested } from "../../shared/pending-refresh";
  import { permissionLabels } from "../../shared/permissions";
  import type { Credential, IssuedCredential } from "../../shared/types";
  import Advanced from "../../ui/Advanced.svelte";
  import Button from "../../ui/Button.svelte";
  import ConfirmDialog from "../../ui/ConfirmDialog.svelte";
  import CopyButton from "../../ui/CopyButton.svelte";
  import LinkButton from "../../ui/LinkButton.svelte";
  import AccessLog from "./AccessLog.svelte";
  import NewKey from "./NewKey.svelte";

  const PAGE = "/settings/access";

  let {
    notice,
    making,
    onnavigate,
    onvisit,
    onexpired,
  }: {
    /** What became of a key when no page was open to say it. The next visit does. */
    notice: { text: string };
    /** The page that makes a key, instead of the list. */
    making: boolean;
    onnavigate: (event: MouseEvent, path: string) => void;
    onvisit: (path: string) => void;
    onexpired: () => void;
  } = $props();

  let keys = $state.raw<Credential[] | null>(null);
  let cursor = $state<string | null>(null);
  let error = $state("");
  let loading = $state(false);
  let issued = $state.raw<IssuedCredential | null>(null);
  let removing = $state.raw<Credential | null>(null);
  let working = $state(false);
  let removeError = $state("");
  let status = $state("");
  let open = $state(false);
  /** A person who opened more pages keeps them. */
  let more = false;
  let reading: AbortController | undefined;
  let closed = false;

  let now = $state.raw(new Date());
  const ended = (key: Credential): boolean =>
    Boolean(key.revoked_at) ||
    (key.expires_at !== null && new Date(key.expires_at) <= now);
  const active = $derived(keys?.filter((key) => !ended(key)));
  const old = $derived(keys?.filter(ended) ?? []);

  const when = (at: string): string => shortTime(at, now, true);

  function facts(key: Credential): string {
    const may = key.scopes.map((scope) => permissionLabels[scope] ?? scope);
    const used = key.revoked_at
      ? `Removed ${when(key.revoked_at)}`
      : key.last_used_at
        ? `Last used ${when(key.last_used_at)}`
        : "Never used";
    const end = key.expires_at
      ? ` ${ended(key) && !key.revoked_at ? "Ended" : "Ends"} ${when(key.expires_at)}.`
      : "";
    return `Can ${new Intl.ListFormat("en-US").format(may)}. ${used}.${end}`;
  }

  function failed(failure: unknown): string {
    if (isUnauthorized(failure)) onexpired();
    return errorMessage(failure);
  }

  async function load(next = false): Promise<void> {
    more = next;
    reading?.abort();
    const { signal } = (reading = new AbortController());
    loading = true;
    try {
      const page = await api.credentials((next && cursor) || undefined, signal);
      if (signal.aborted) return;
      keys = next && keys ? appendUnique(keys, page.items) : page.items;
      cursor = page.next_cursor;
      if (!making && !document.hidden) now = new Date();
      error = "";
    } catch (failure) {
      if (!signal.aborted) error = failed(failure);
    } finally {
      if (!signal.aborted) loading = false;
    }
  }

  async function remove(): Promise<void> {
    if (!removing || working) return;
    working = true;
    removeError = "";
    try {
      await api.revokeCredential(removing.id);
      removing = null;
      status = "Key removed.";
      await load();
    } catch (failure) {
      removeError = failed(failure);
    } finally {
      working = false;
    }
  }

  function made(key: IssuedCredential): void {
    if (making && !issued) {
      issued = key;
      status = "";
      void restoreFocusToHeading();
    } else {
      tell(
        `The key for ${key.name} was generated after you left its page, so you did not see it. Remove it, and generate a new one.`,
      );
    }
  }

  function tell(text: string): void {
    if (closed) notice.text = text;
    else status = text;
    if (!making && !closed) void load();
  }

  // The list can be old after a new key, which is shown only on its own page.
  $effect(() => {
    if (making) return;
    untrack(() => {
      issued = null;
      if (notice.text) status = notice.text;
      notice.text = "";
      void load();
    });
  });
  $effect(() => {
    if (making) return;
    let timer: ReturnType<typeof setInterval> | undefined;
    function updateTime(): void {
      now = new Date();
    }
    function watchVisibility(): void {
      clearInterval(timer);
      if (document.hidden) return;
      updateTime();
      timer = setInterval(updateTime, 30_000);
    }
    watchVisibility();
    document.addEventListener("visibilitychange", watchVisibility);
    return () => {
      clearInterval(timer);
      document.removeEventListener("visibilitychange", watchVisibility);
    };
  });
  const stopRefreshRequests = onRefreshRequested(() => {
    // The list is not on the page while a key is made.
    if (error || !(more || making)) void keepFocus(() => load(), [pageHeading]);
  });
  onDestroy(() => {
    closed = true;
    reading?.abort();
    stopRefreshRequests();
  });
</script>

{#snippet row(key: Credential)}
  <li class="link-row link-row-static action-row">
    <span>
      <strong><bdi>{key.name}</bdi></strong>
      <span class="metadata">{facts(key)}</span>
    </span>
    {#if !ended(key)}<Button
        onclick={() => {
          removeError = status = "";
          removing = key;
        }}
      >
        Remove key <span class="sr-only">{key.name}</span>
      </Button>{/if}
  </li>
{/snippet}

<div class="page-parts page-column">
  {#if making && issued}
    {const key = $derived(issued)}
    <h1 id="page-heading" tabindex="-1">
      {key.token ? "Save this key now" : "This key was already generated"}
    </h1>
    <p>
      {key.token
        ? "BunnyUI shows it only once. Never put it in a web address or a picture."
        : "BunnyUI shows a key only once. If you did not save it, remove it and generate a new one."}
    </p>
    <p class="action-status" role="status">{status}</p>
    {#if key.token}<div class="ui-field">
        <label for="issued-token">Key for <bdi>{key.name}</bdi></label>
        <textarea
          id="issued-token"
          class="access-token"
          data-unsaved
          readonly
          value={key.token}
          autocomplete="off"
          spellcheck="false"
          onfocus={(event) => event.currentTarget.select()}></textarea>
      </div>{/if}
    <div class="actions">
      <Button variant="primary" onclick={() => onvisit(PAGE)}>
        {key.token ? "I saved this key" : "Show my API keys"}
      </Button>
      {#if key.token}<CopyButton text={key.token} what="Key">
          Copy
        </CopyButton>{/if}
    </div>
  {:else if making}
    <NewKey
      {onexpired}
      oncancel={() => onvisit(PAGE)}
      onmade={made}
      onfailed={tell}
    />
  {:else}
    <h1 id="page-heading" tabindex="-1">Sharing and access</h1>
    <p>An API key lets another program use BunnyUI.</p>
    <p class="action-status" role="status">{status}</p>
    {#if error}<p class="field-error" role="alert">{error}</p>
      <div>
        <Button
          pending={loading}
          onclick={() => void keepFocus(() => load(), [pageHeading])}
        >
          Try again
        </Button>
      </div>{/if}
    {#if active?.length}<ul class="link-rows" aria-label="API keys">
        {#each active as key (key.id)}{@render row(key)}{/each}
      </ul>{:else if active}<p class="metadata">
        {cursor || old.length
          ? "No active API keys in this list."
          : "No API keys yet."}
      </p>
    {:else if !error}<p class="metadata" role="status">Loading the API keys…</p>
    {/if}
    <div class="actions">
      <LinkButton href={`${PAGE}/new`} variant="primary" {onnavigate}>
        New API key
      </LinkButton>
      {#if cursor}<Button
          pending={loading}
          onclick={() => void keepFocus(() => load(true), [pageHeading])}
        >
          Show more API keys
        </Button>{/if}
    </div>
    <Advanced
      label={old.length
        ? "Old API keys and the last 24 hours"
        : "What happened in the last 24 hours"}
      bind:open
    >
      {#if old.length}
        <h2>Old API keys</h2>
        <ul class="link-rows" aria-label="Old API keys">
          {#each old as key (key.id)}{@render row(key)}{/each}
        </ul>
      {/if}
      {#if open}<AccessLog {onexpired} />{/if}
    </Advanced>
  {/if}
</div>

<ConfirmDialog
  open={removing !== null}
  title={`Remove the API key ${removing?.name ?? ""}?`}
  description="Programs that use this key stop working at once. This cannot be undone."
  action="Remove key"
  pending={working}
  pendingLabel="Removing…"
  error={removeError}
  focusFallback={pageHeading}
  oncancel={() => {
    removing = null;
  }}
  onconfirm={() => void remove()}
/>
