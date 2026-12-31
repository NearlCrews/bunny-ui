<script lang="ts">
  import { tick, untrack } from "svelte";
  import type {
    FleetRadio,
    PageFleetRadio,
  } from "../../../../../contracts/foundation-client/types.gen";
  import {
    errorMessage,
    ApiError,
    isPermissionDenied,
    request,
  } from "../../shared/api";
  import { restoreLostFocus } from "../../shared/focus";
  import { protocolName, pluralize } from "../../shared/format";
  import { fleetHref, isPlainClick } from "../../shared/navigation";
  import Advanced from "../../ui/Advanced.svelte";
  import Button from "../../ui/Button.svelte";
  import LazyFeature from "../../ui/LazyFeature.svelte";
  import AccessDenied from "../../ui/AccessDenied.svelte";
  import Field from "../../ui/Field.svelte";
  import LinkButton from "../../ui/LinkButton.svelte";
  import LinkRow from "../../ui/LinkRow.svelte";
  import { fleetQuery, firmwareLabel, pathLabel, reportedTime } from "./facts";
  import FleetDetails from "./FleetDetails.svelte";
  import { type Setting, TITLES } from "./owner";

  const loadOwner = () => import("./OwnerPage.svelte");
  let {
    subpath,
    canAdd,
    canObserve,
    canCommand,
    held,
    permissionRevision,
    onvisit,
    onnavigate,
  }: {
    subpath: string | null;
    canCommand: boolean;
    held: boolean;
    permissionRevision: number;
    onvisit: (href: string) => void;
    canAdd: boolean;
    canObserve: boolean;
    onnavigate: (event: MouseEvent, href: string) => void;
  } = $props();

  const parts = $derived(subpath?.split("/") ?? []);
  const target = $derived(parts[0] ? decodeURIComponent(parts[0]) : null);
  const section = $derived(parts[1] ?? "");
  const receipt = $derived(section === "activity" ? (parts.at(-1) ?? "") : "");
  const setting = $derived(
    parts[2] && parts[2] in TITLES ? (parts[2] as Setting) : "name",
  );
  const settingTitle = $derived(TITLES[setting]);
  const byKey = $derived(parts[2] === "pending");
  let search = $state(""),
    protocol = $state(""),
    network = $state(""),
    attachment = $state("");
  let filter = $state.raw({
    search: "",
    protocol: "",
    network: "",
    attachment: "",
  });
  const filtered = $derived(
    Object.values(filter).some((value) => value.trim()),
  );
  let cursors = $state.raw<string[]>([]);
  let revision = $state(0);
  let results = $state.raw<PageFleetRadio | null>(null);
  let radio = $state.raw<FleetRadio | null>(null);
  const showsOwner = $derived(canAdd && !!radio);
  let loading = $state(false);
  let failure = $state("");
  let restartPaging = $state(false);
  let missingRadio = $state(false);
  const savedRecord = $derived(
    receipt || (section === "access" && missingRadio),
  );
  let savedQuery: string | null = null;
  let focusResults = false;
  let status = $state<HTMLElement>();
  let opener: { href: string; scroll: number } | null = null;

  function apply(clear = false): void {
    if (clear) search = protocol = network = attachment = "";
    filter = { search, protocol, network, attachment };
    cursors = [];
    savedQuery = null;
    revision++;
  }

  function changePage(next: string[]): void {
    focusResults = true;
    cursors = next;
  }

  function openRadio(event: MouseEvent, href: string): void {
    if (isPlainClick(event)) {
      opener = {
        href,
        scroll: document.querySelector(".app-panel-content")?.scrollTop ?? 0,
      };
    }
    onnavigate(event, href);
  }

  async function restoreRow(): Promise<void> {
    const previous = opener;
    opener = null;
    if (!previous) return;
    await tick();
    const link = document.querySelector<HTMLElement>(
      `.app-panel-content a[href="${CSS.escape(previous.href)}"]`,
    );
    if (link) {
      link.focus({ preventScroll: true });
      document
        .querySelector(".app-panel-content")
        ?.scrollTo(0, previous.scroll);
    }
  }

  $effect(() => {
    void revision;
    const id = target;
    const key = fleetQuery({
      ...filter,
      page_cursor: cursors.at(-1),
      limit: "25",
    });
    failure = "";
    restartPaging = false;
    missingRadio = false;
    radio = null;
    if (!canObserve) {
      loading = false;
      results = null;
      savedQuery = null;
      return;
    }
    if (!id && savedQuery === key) {
      loading = false;
      void restoreRow();
      return;
    }
    const controller = new AbortController();
    const signal = AbortSignal.any([
      controller.signal,
      AbortSignal.timeout(10_000),
    ]);
    loading = true;
    if (!id) {
      results = null;
      savedQuery = null;
    }
    async function read(): Promise<void> {
      try {
        if (id) {
          const found = await request<FleetRadio>(
            `/fleet/${encodeURIComponent(id)}`,
            { signal },
          );
          if (signal.aborted) return;
          if (found.id !== id)
            throw new ApiError(
              409,
              "target_mismatch",
              "These details belong to a different radio. Load them again.",
            );
          radio = found;
        } else {
          const found = await request<PageFleetRadio>(`/fleet?${key}`, {
            signal,
          });
          if (!signal.aborted) {
            results = found;
            savedQuery = key;
            if (focusResults) {
              focusResults = false;
              void tick().then(() => restoreLostFocus([() => status]));
            } else void restoreRow();
          }
        }
      } catch (error) {
        if (controller.signal.aborted) return;
        if (isPermissionDenied(error)) {
          results = null;
          savedQuery = null;
        }
        restartPaging =
          !id &&
          !!cursors.length &&
          error instanceof ApiError &&
          (error.code === "page_epoch_changed" ||
            error.code === "invalid_page_cursor");
        missingRadio =
          !!id && error instanceof ApiError && error.status === 404;
        failure = missingRadio
          ? "This radio is no longer in the fleet."
          : signal.aborted
            ? "Reading the saved radio information timed out."
            : errorMessage(error);
      } finally {
        if (!controller.signal.aborted) loading = false;
      }
    }
    untrack(() => void read());
    return () => controller.abort();
  });
</script>

<h1 id="page-heading" tabindex="-1">
  <bdi>
    {section === "activity"
      ? "Radio management activity"
      : section === "access"
        ? `${settingTitle} access for ${radio?.name ?? target}`
        : section === "settings"
          ? `${settingTitle} on ${radio?.name ?? "this radio"}`
          : target
            ? (radio?.name ?? "Radio details")
            : "Radio management"}
  </bdi>
</h1>
{#if !target}
  <form
    onsubmit={(event) => {
      event.preventDefault();
      apply();
    }}
  >
    <Field
      id="fleet-search"
      label="Find a radio by name or ID"
      type="search"
      bind:value={search}
      maxlength={120}
    />
    <Advanced label="Filter radios">
      <div class="ui-field">
        <label for="fleet-protocol">Protocol</label>
        <select id="fleet-protocol" bind:value={protocol}>
          <option value="">Any protocol</option>
          <option value="meshtastic">Meshtastic</option>
          <option value="meshcore">MeshCore</option>
        </select>
      </div>
      <Field
        id="fleet-network"
        label="Mesh group ID"
        type="search"
        bind:value={network}
        maxlength={120}
      />
      <div class="ui-field">
        <label for="fleet-attachment">Connection</label>
        <select id="fleet-attachment" bind:value={attachment}>
          <option value="">Any connection</option>
          <option value="bound">Has a verified connection</option>
          <option value="other">No verified connection</option>
        </select>
      </div>
    </Advanced>
    <div class="actions">
      <Button type="submit" variant="primary">Search</Button>
      {#if filtered}<Button onclick={() => apply(true)}>
          Clear filters
        </Button>{/if}
    </div>
  </form>
{/if}
{#if section && !canAdd}
  <AccessDenied>This account cannot view saved radio settings.</AccessDenied>
{:else if loading && !savedRecord}
  <p role="status">Reading saved radio information…</p>
{:else if failure && !savedRecord}
  <p class="field-error" role="alert">{failure}</p>
  <Button
    onclick={() => {
      if (restartPaging) changePage([]);
      savedQuery = null;
      revision++;
    }}
  >
    {restartPaging ? "Return to first page" : "Try again"}
  </Button>
{:else if radio || savedRecord || (!canObserve && section && canAdd)}
  {#if !section && radio}<FleetDetails
      {radio}
      protectedFacts={showsOwner}
    />{/if}
  {#if showsOwner || (section && canAdd && (savedRecord || !canObserve))}
    {#key `${target}:${canCommand}:${permissionRevision}`}
      <LazyFeature load={loadOwner} title="Radio settings">
        {#snippet children({ default: OwnerPage })}
          <OwnerPage
            target={target ?? ""}
            {radio}
            {section}
            {setting}
            {receipt}
            {byKey}
            {canCommand}
            {held}
            {onnavigate}
            {onvisit}
          />
        {/snippet}
      </LazyFeature>
    {/key}
  {:else if section}
    <p>This radio supports observation only.</p>
  {/if}
{:else if !target && results}
  {#if results.changed_since_start}<p class="metadata">
      The fleet changed while you were browsing. Search again to start from the
      latest list.
    </p>{/if}
  {#if results.items.length}
    <p role="status" tabindex="-1" bind:this={status}>
      {#if results.changed_since_start}
        {pluralize(results.items.length, "radio")} on this page. Current total: {results.total}.
      {:else}
        Showing {cursors.length * 25 + 1} to {cursors.length * 25 +
          results.items.length} of {pluralize(results.total, "radio")}.
      {/if}
    </p>
    <ul class="link-rows" aria-label="Radios">
      {#each results.items as item (item.id)}
        <LinkRow
          title={item.name}
          detail={`${protocolName(item.protocol)} · ${item.network_id}`}
          href={fleetHref(item.id)}
          onnavigate={openRadio}
        >
          <span class="metadata">
            <bdi>
              {item.sources[0]
                ? pathLabel(item.sources[0])
                : "No connection recorded"}{item.sources.length > 1
                ? ` (+${item.sources.length - 1} more)`
                : ""}
            </bdi>
          </span>
          <span class="metadata">
            Firmware: <bdi>{firmwareLabel(item)}</bdi> · Last heard: {reportedTime(
              item.last_heard_at,
            )}
          </span>
        </LinkRow>
      {/each}
    </ul>
  {:else}
    <p role="status" tabindex="-1" bind:this={status}>
      {cursors.length
        ? "No radios remain on this page."
        : filtered
          ? "No radios match these filters."
          : "No radios yet."}
    </p>
    {#if !cursors.length && !filtered && canAdd}<LinkButton
        href="/sources/add"
        {onnavigate}
      >
        Add a connection
      </LinkButton>{/if}
  {/if}
  {#if cursors.length || results.next_cursor}
    <div class="actions" aria-label="Radio pages" role="group">
      {#if cursors.length}<Button
          onclick={() => {
            changePage(cursors.slice(0, -1));
          }}
        >
          Previous page
        </Button>{/if}
      {#if results.next_cursor}<Button
          onclick={() => {
            if (results?.next_cursor)
              changePage([...cursors, results.next_cursor]);
          }}
        >
          Next page
        </Button>{/if}
    </div>
  {/if}
{/if}
