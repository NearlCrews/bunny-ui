<script lang="ts">
  import { onDestroy, onMount, untrack } from "svelte";
  import { isPermissionDenied } from "../../shared/api";
  import {
    keepFocus,
    pageHeading,
    restoreFocusToHeading,
  } from "../../shared/focus";
  import { protocolName } from "../../shared/format";
  import { sourceStateLabel } from "../../shared/record-labels";
  import type { Network } from "../../shared/sources-api";
  import type { Snapshot } from "../../shared/types";
  import AccessDenied from "../../ui/AccessDenied.svelte";
  import Button from "../../ui/Button.svelte";
  import FactGrid from "../../ui/FactGrid.svelte";
  import LinkRow from "../../ui/LinkRow.svelte";
  import Notice from "../../ui/Notice.svelte";
  import { createAdminAccess } from "./admin-access.svelte";
  import ChannelKeys from "./ChannelKeys.svelte";
  import { publicFacts } from "./facts";
  import RadioForm from "./RadioForm.svelte";
  import { RefreshScheduler } from "./refresh-scheduler";
  import ServerForm from "./ServerForm.svelte";
  import { sourceError } from "./source-errors";
  import {
    newest,
    readConfigured,
    type SourceBody,
    type SourceItem,
    withSaved,
  } from "./source-item";
  import SourcePage from "./SourcePage.svelte";

  const LIVENESS_REFRESH_MS = 30_000;
  const HOME = "/sources/settings";
  const PAGES = [
    ["new-radio", "Meshtastic radio", "By its address and radio ID"],
    ["new-meshcore", "MeshCore radio", "A radio or a repeater"],
    ["new-server", "Custom MQTT server", "Your own server and topics"],
    ["channels", "Channel passwords", "To read messages from an MQTT server"],
  ] as const;

  /** The titles of the pages, so that the title stays while a page loads. */
  const TITLES: Record<string, string> = {
    "new-radio": "New Meshtastic radio",
    "new-meshcore": "New MeshCore radio",
    "new-server": "Custom MQTT server",
    channels: "Channel passwords",
  };

  let {
    page = null,
    snapshot,
    permissions = [],
    permissionRevision = 0,
    onnavigate,
    onvisit,
    onpermissiondenied,
    onrefresh,
    onrecheck,
  }: {
    /** The last part of the address: a kind to add, the channel passwords, or a connection. */
    page?: string | null;
    snapshot: Snapshot | null;
    permissions?: string[];
    permissionRevision?: number;
    onnavigate: (event: MouseEvent, href: string) => void;
    onvisit: (path: string) => void;
    onpermissiondenied?: () => void;
    onrefresh?: () => void | Promise<void>;
    /** Asks the server for the permissions again. */
    onrecheck?: () => void;
  } = $props();

  const access = createAdminAccess({
    permissions: () => permissions,
    revision: () => permissionRevision,
    ondenied: () => onpermissiondenied?.(),
  });
  const admin = $derived(access.admin);
  let items = $state.raw<SourceItem[]>([]);
  let networks = $state.raw<Network[]>([]);
  let loaded = $state(false);
  let error = $state("");
  /**
   * The connection as it was when its form opened. A refresh must not give the
   * answers a newer version, because the save would undo what someone else did.
   */
  let editing = $state.raw<SourceItem | null>(null);
  let result = $state.raw({ id: "", text: "" });
  let lastCursor: string | null = null;

  const item = $derived(items.find(({ source }) => source.id === page));
  const reported = $derived(snapshot?.sources.find(({ id }) => id === page));
  const adds = $derived(page?.startsWith("new-") ?? false);
  /** The ID of a new connection that no list had yet. */
  let awaited = $state("");
  const arriving = $derived(!item && page !== null && awaited === page);

  const scheduler = new RefreshScheduler({
    run: async (signal, mode) => {
      if (mode !== "background") error = "";
      try {
        const read = await readConfigured(signal);
        if (signal.aborted) return;
        // The page that was asked for replaces the heading that waited.
        const waited =
          (!loaded || arriving) && document.activeElement === pageHeading();
        items = newest(read.items, items);
        // A connection that leaves the list again was deleted, so nothing waits for it.
        if (items.some(({ source }) => source.id === awaited)) awaited = "";
        // Meshes are never deleted, so a list from before a new one keeps it.
        const ids = new Set(read.networks.map(({ id }) => id));
        networks = [
          ...read.networks,
          ...networks.filter(({ id }) => !ids.has(id)),
        ];
        error = "";
        loaded = true;
        if (waited) void restoreFocusToHeading();
      } catch (failure) {
        if (signal.aborted) return;
        if (isPermissionDenied(failure)) access.revoke();
        else error = sourceError(failure);
      }
    },
  });
  onDestroy(() => scheduler.dispose());

  $effect(() => {
    const allowed = admin;
    untrack(() => {
      if (allowed) {
        lastCursor = snapshot?.cursor ?? null;
        scheduler.request("initial");
        return;
      }
      scheduler.reset();
      items = [];
      networks = [];
      loaded = false;
      error = "";
      editing = null;
      result = { id: "", text: "" };
      awaited = "";
      void restoreFocusToHeading();
    });
  });

  $effect(() => {
    const cursor = snapshot?.cursor ?? null;
    untrack(() => {
      if (!admin || !cursor || cursor === lastCursor) return;
      lastCursor = cursor;
      scheduler.request("background");
    });
  });

  $effect(() => {
    void page;
    untrack(() => {
      editing = null;
      if (result.id !== page) result = { id: "", text: "" };
      // A new channel password also changes the version of its connections.
      if (admin && loaded) scheduler.request("background");
    });
  });

  onMount(() => {
    const timer = setInterval(() => {
      if (document.visibilityState === "hidden") return;
      void Promise.resolve(onrefresh?.()).catch(() => undefined);
      if (admin) scheduler.request("background");
    }, LIVENESS_REFRESH_MS);
    return () => clearInterval(timer);
  });

  function created(network: Network): void {
    networks = [...networks.filter(({ id }) => id !== network.id), network];
  }

  function show(opened: SourceItem | null): void {
    editing = opened;
    result = { id: "", text: "" };
    void restoreFocusToHeading();
  }

  function closeForm(): void {
    show(null);
    scheduler.request("manual");
  }

  function saved(
    id: string,
    revision: number,
    body: SourceBody,
    text: string,
  ): void {
    items = withSaved(items, id, revision, body);
    result = { id, text };
    scheduler.request("manual");
  }

  function changed(id: string, revision: number, body: SourceBody): void {
    show(null);
    saved(id, revision, body, "Saved.");
  }

  function added(id: string, revision: number, body: SourceBody): void {
    awaited = id;
    saved(id, revision, body, "Saved. Turn it on when you are ready.");
    onvisit(`${HOME}/${id}`);
  }

  function deleted(id: string): void {
    items = items.filter(({ source }) => source.id !== id);
    void onrefresh?.();
    onvisit("/sources");
  }

  const shared = $derived({ networks, oncreatednetwork: created });
</script>

<div class="page-column page-parts">
  {#if !page}
    <h1 id="page-heading" tabindex="-1">Set up by hand</h1>
    <p>For what the guided steps do not find.</p>
    {#if admin}
      <ul class="link-rows" aria-label="Ways to set up by hand">
        {#each PAGES as [path, title, detail] (path)}
          <LinkRow {title} {detail} href={`${HOME}/${path}`} {onnavigate} />
        {/each}
      </ul>
    {/if}
  {:else if admin && !loaded}
    <h1 id="page-heading" tabindex="-1">
      {TITLES[page] ?? reported?.name ?? "Connection"}
    </h1>
    {#if error}
      <p class="field-error" role="alert">{error}</p>
      <div class="actions">
        <Button
          onclick={() =>
            void keepFocus(() => scheduler.request("manual"), [pageHeading])}
        >
          Try again
        </Button>
      </div>
    {:else}<p class="action-status" role="status">Loading…</p>{/if}
  {:else if admin && adds}
    {#key page}
      {#if page === "new-server"}
        <ServerForm
          source={null}
          {...shared}
          onsaved={added}
          onclose={() => onvisit(HOME)}
        />
      {:else}
        <RadioForm
          kind={page === "new-meshcore" ? "meshcore" : "meshtastic"}
          source={null}
          canCommand={false}
          {...shared}
          onsaved={added}
          onclose={() => onvisit(HOME)}
        />
      {/if}
    {/key}
  {:else if admin && page === "channels"}
    <ChannelKeys {...shared} />
  {:else if editing && editing.source.id === page}
    {#if editing.kind === "server"}
      <ServerForm
        source={editing.source}
        {...shared}
        onsaved={changed}
        onclose={closeForm}
      />
    {:else}
      <RadioForm
        kind={editing.kind}
        source={editing.source}
        canCommand={permissions.includes("radio:command")}
        {...shared}
        onsaved={changed}
        onclose={closeForm}
      />
    {/if}
  {:else if item}
    {#key page}
      <SourcePage
        {item}
        {networks}
        status={result.id === page ? result.text : ""}
        onsaved={saved}
        ondeleted={deleted}
        onstale={() => scheduler.request("manual")}
        onedit={() => show(item)}
      />
    {/key}
  {:else if reported && !arriving}
    <div>
      <h1 id="page-heading" tabindex="-1"><bdi>{reported.name}</bdi></h1>
      <p class="metadata">
        {protocolName(reported.protocol)}, {sourceStateLabel(
          reported.state,
        ).toLowerCase()}
      </p>
    </div>
    <FactGrid facts={publicFacts(reported).facts} />
  {:else if arriving}
    <h1 id="page-heading" tabindex="-1">Connection</h1>
    <p class="action-status" role="status">Saved. Loading…</p>
  {:else}
    <h1 id="page-heading" tabindex="-1">Connection</h1>
    {#if admin}<p>This connection does not exist.</p>{/if}
  {/if}
  {#if loaded && error}<p class="field-error" role="alert">
      {error} BunnyUI shows what it read before.
    </p>{/if}
  {#if !admin}
    <AccessDenied
      title="Only an administrator can see and change the settings"
      onrecheck={access.lost ? onrecheck : undefined}
    >
      Your account is not an administrator.
    </AccessDenied>
  {:else if snapshot?.fixture && item && !editing}
    <Notice>
      This is a demonstration with fictional data. A real connection cannot be
      turned on here.
    </Notice>
  {/if}
</div>
