<script lang="ts">
  import { untrack } from "svelte";
  import {
    ApiError,
    errorMessage,
    isUnauthorized,
    MutationKey,
  } from "../../shared/api";
  import { focusLinkTo, restoreFocusToHeading } from "../../shared/focus";
  import type { Snapshot } from "../../shared/types";
  import {
    type VirtualNode,
    virtualNodesApi,
  } from "../../shared/virtual-nodes-api";
  import AccessDenied from "../../ui/AccessDenied.svelte";
  import Advanced from "../../ui/Advanced.svelte";
  import LinkRow from "../../ui/LinkRow.svelte";
  import Notice from "../../ui/Notice.svelte";
  import { createAdminAccess } from "./admin-access.svelte";
  import { createPhoneData } from "./phone-data.svelte";
  import PublicationForm from "./PublicationForm.svelte";
  import type { WebName } from "../../shared/web-name-api";
  import PublicationSection from "./PublicationSection.svelte";
  import { tokenAction, tokenProblem, tokenStateLabel } from "./publications";
  import TailscaleToken from "./TailscaleToken.svelte";
  import {
    follow,
    isEdited,
    type VirtualNodeForm,
    virtualNodeForm,
  } from "./virtual-node-form";
  import VirtualNodeEditor from "./VirtualNodeEditor.svelte";
  import VirtualNodeList from "./VirtualNodeList.svelte";
  import VirtualNodePage from "./VirtualNodePage.svelte";
  import VirtualNodeReview from "./VirtualNodeReview.svelte";
  import {
    freePort,
    PHONE_HOME,
    type VirtualNodeAction,
    type VirtualNodeDraft,
  } from "./virtual-nodes";

  interface NameForm {
    label: string;
    /** Also for the other changes of the names, so that a retry stays the same request. */
    keys: MutationKey;
  }

  const NEW = "new";
  const TOKEN = "token";

  let {
    page,
    webName,
    title,
    snapshot,
    permissions,
    permissionRevision,
    onnavigate,
    onvisit,
    onpermissiondenied,
    onrecheck,
  }: {
    /** What follows the address of the phone app: a page, or the ID of a connection and its page. */
    page: string;
    /** The name of the web page, which one connection can use. */
    webName: WebName | null;
    title: string;
    snapshot: Snapshot | null;
    permissions: readonly string[];
    permissionRevision: number;
    onnavigate: (event: MouseEvent, href: string) => void;
    onvisit: (path: string) => void;
    onpermissiondenied: () => void;
    /** Asks the server for the permissions again. */
    onrecheck: () => void;
  } = $props();
  const access = createAdminAccess({
    permissions: () => permissions,
    revision: () => permissionRevision,
    ondenied: () => onpermissiondenied(),
  });
  const has = (...wanted: string[]): boolean =>
    wanted.every((item) => access.permissions.includes(item));
  const admin = $derived(has("admin"));
  const canChange = $derived(has("admin", "radio:command"));
  const canEnable = $derived(
    canChange && has("messages:read", "messages:send"),
  );

  let working = $state(false);
  const data = createPhoneData({
    admin: () => admin,
    working: () => working,
    ondenied: () => onpermissiondenied(),
  });
  const id = $derived(page.split("/", 1)[0] ?? "");
  const part = $derived(page.slice(id.length + 1));
  const node = $derived(data.nodes?.find((item) => item.id === id));
  const radio = $derived(node ? radioName(node.settings.source_id) : "");

  /** What a person typed stays while they visit another page of the phone app. */
  const forms = $state<Record<string, VirtualNodeForm>>({});
  const nameForms = $state<Record<string, NameForm>>({});
  /** The form that this page shows. */
  const formId = $derived.by(() => {
    if (!canChange || !data.radios.length) return null;
    if (page === NEW || (page === "" && data.nodes?.length === 0)) return NEW;
    return part === "settings" &&
      node &&
      (canEnable || !node.settings.enabled) &&
      node.id
      ? node.id
      : null;
  });

  const keys = new MutationKey();
  const tokenKeys = new MutationKey();
  let asked = $state.raw<{
    action: VirtualNodeAction;
    node: VirtualNode;
  } | null>(null);
  let actionError = $state("");
  /** What the last change did, for the page that it belongs to. */
  let said = $state.raw({ page: "", text: "" });
  /** The pages with an open advanced section, so that Back finds the row in it. */
  const opened = $state<Record<string, boolean>>({});

  $effect(() => {
    if (!canEnable) {
      for (const [key, form] of Object.entries(forms))
        if (!canChange || form.node?.settings.enabled) delete forms[key];
      for (const key of Object.keys(nameForms)) delete nameForms[key];
      if (!canChange || asked?.action === "on") asked = null;
    }
  });
  // A form starts from what is stored now, unless it holds answers.
  $effect(() => {
    const key = formId;
    untrack(() => {
      if (key === null || (forms[key] && isEdited(forms[key]))) return;
      forms[key] = virtualNodeForm(
        key === NEW ? null : (node ?? null),
        data.radios[0]?.id,
        freePort(data.nodes ?? []),
      );
    });
  });
  $effect(() => {
    if (part.startsWith("name") && node && canEnable && !nameForms[node.id])
      nameForms[node.id] = { label: "", keys: new MutationKey() };
  });
  let shown = untrack(() => page);
  $effect(() => {
    const now = page;
    untrack(() => {
      if (now === shown) return;
      const before = shown;
      shown = now;
      actionError = "";
      if (!working) asked = null;
      if (said.page !== now) said = { page: now, text: "" };
      // Going further in starts at the heading.
      if (before && !now.startsWith(`${before}/`))
        void focusLinkTo(`${PHONE_HOME}/${before}`);
    });
  });
  // Someone else can delete what this page shows.
  const gone = $derived(
    data.nodes !== null && !node && !["", NEW, TOKEN].includes(page),
  );
  $effect(() => {
    if (gone) void restoreFocusToHeading();
  });

  function radioName(source: string): string {
    return (
      data.radios.find((item) => item.id === source)?.settings.name ??
      snapshot?.sources.find((item) => item.id === source)?.name ??
      "one of your radios"
    );
  }

  /** Show the result on its page. A person who went elsewhere stays there. */
  function finish(from: string, to: string, text: string): void {
    said = { page: to, text };
    if (page === from && from !== to)
      onvisit(to ? `${PHONE_HOME}/${to}` : PHONE_HOME);
  }

  function saved(key: string, next: VirtualNode): void {
    const from = formId === key ? page : next.id;
    data.accept(next);
    delete forms[key];
    finish(
      from,
      next.id,
      `${next.settings.name} saved.${next.settings.enabled ? "" : " It is off."}`,
    );
  }

  function closeForm(key: string): void {
    delete forms[key];
    data.refresh();
    onvisit(key === NEW ? PHONE_HOME : `${PHONE_HOME}/${key}`);
  }

  function choose(target: VirtualNode, action: VirtualNodeAction): void {
    actionError = "";
    said = { page, text: "" };
    asked = { action, node: target };
    // Closing access needs no second thought.
    if (action === "off" || action === "end") void act();
  }

  /** Nothing is stored until a person confirmed who can connect. */
  function turnOnNew(settings: VirtualNodeDraft): void {
    if (forms[NEW]) forms[NEW].error = "";
    choose({ id: "", revision: 0, settings }, "on");
  }

  async function act(): Promise<void> {
    if (!asked || working) return;
    const { action, node: before } = asked;
    const { id: target, revision, settings } = before;
    const { name } = settings;
    const from = page;
    const key = keys.forBody([
      action,
      target,
      revision,
      target ? null : settings,
    ]);
    working = true;
    actionError = "";
    try {
      if (action === "delete") {
        await virtualNodesApi.remove(target, revision, key);
        data.forget(target);
        delete forms[target];
        finish(from, "", `${name} deleted.`);
      } else {
        const next = await change(action, before, key);
        data.accept(next);
        if (forms[target]) follow(forms[target], before, next);
        if (!target) delete forms[NEW];
        finish(
          from,
          next.id,
          {
            on: `${name} is on.`,
            off: `${name} is off. Its apps were disconnected.`,
            allow: `Apps can change radio settings through ${name} for 1 hour.`,
            end: `${name} refuses settings changes.`,
          }[action],
        );
      }
      asked = null;
      // The button that was used is gone or renamed after most of these changes.
      void restoreFocusToHeading();
    } catch (failure) {
      if (isUnauthorized(failure)) return;
      if (target) actionError = errorMessage(failure);
      else if (forms[NEW]) forms[NEW].error = errorMessage(failure);
      if (!target || action === "off" || action === "end") asked = null;
      // The next choice starts from what is stored now.
      if (failure instanceof ApiError) data.refresh();
    } finally {
      working = false;
    }
  }

  function change(
    action: Exclude<VirtualNodeAction, "delete">,
    { id: target, revision, settings }: VirtualNode,
    key: string,
  ): Promise<VirtualNode> {
    if (action === "allow" || action === "end")
      return virtualNodesApi.allowSettings(
        target,
        { allowed: action === "allow", revision },
        key,
      );
    const body = {
      ...settings,
      enabled: action === "on",
      // An absent choice means that apps may send.
      can_send: settings.can_send !== false,
    };
    return target
      ? virtualNodesApi.save(target, { ...body, revision }, key)
      : virtualNodesApi.create(body, key);
  }
</script>

{#snippet loading()}
  {#if !data.error}<p class="action-status" role="status">Loading…</p>{/if}
{/snippet}

{#snippet link(href: string, text: string)}
  <p>
    <a {href} onclick={(event) => onnavigate(event, href)}>{text}</a>
  </p>
{/snippet}

{#snippet tokenRow()}
  {#if data.token}
    <ul class="link-rows" aria-label="Tailscale">
      <LinkRow
        title="Tailscale token"
        detail={data.token.stored
          ? tokenStateLabel(data.token)
          : "For names that work from any network"}
        href={`${PHONE_HOME}/${TOKEN}`}
        {onnavigate}
      />
    </ul>
  {/if}
{/snippet}

{#snippet permissionHint()}
  {#if canChange && !canEnable}<p
      class="field-hint"
      id="virtual-nodes-permission"
    >
      Only an account that can read and send messages can turn this on, or
      change it while it is on.
    </p>{/if}
{/snippet}

<!-- A form, or why there is none. -->
{#snippet editor()}
  {@render permissionHint()}
  {#if formId !== null && forms[formId]}
    {#key formId}
      <!-- An answer can come after the page changed, so the key is fixed. -->
      {const key = untrack(() => formId) as string}
      <!-- A token that was stored once stays in reach, also after the last connection is gone. -->
      <VirtualNodeEditor
        bind:form={forms[key] as VirtualNodeForm}
        bind:open={() => opened[page] ?? false, (on) => (opened[page] = on)}
        radios={data.radios}
        {canEnable}
        first={page === ""}
        onsaved={(next) => saved(key, next)}
        onturnon={turnOnNew}
        onclose={() => closeForm(key)}
        more={page === "" && data.token?.revision ? tokenRow : undefined}
      />
    {/key}
  {:else if !canChange}
    <p>An administrator who can send radio commands can set this up.</p>
  {:else if !data.radiosLoaded}
    <p>Waiting for your radios.</p>
  {:else if !data.radios.length}
    <p>First connect a radio to BunnyUI by cable, Wi-Fi, or Bluetooth.</p>
    {@render link("/sources/add", "Connect a radio")}
  {/if}
{/snippet}

<!-- A changed form can wait on another of these pages. All of them go together. -->
<div
  class="page-column page-parts"
  data-held="/settings/phone"
  data-unsaved={Object.values(forms).some(isEdited) ||
  Object.values(nameForms).some(({ label }) => label.trim())
    ? ""
    : undefined}
>
  {#key page}
    <h1 id="page-heading" tabindex="-1">
      {#if node && !part}<bdi>{node.settings.name}</bdi>{:else}{title}{/if}
    </h1>
  {/key}
  {#if node}
    {const target = $derived(node.settings.target_node_id)}
    <p class="metadata">
      {#if part}<bdi>{node.settings.name}</bdi>{:else if target}Reaches only one
        other radio, <bdi>{target}</bdi>, through
        <bdi>{radio}</bdi>{:else}Uses <bdi>{radio}</bdi>{/if}
    </p>
  {/if}
  <p class="action-status" role="status">
    {said.page === page ? said.text : ""}
  </p>
  <p class="field-error" role="alert">
    {(asked ? "" : actionError) || data.error}
  </p>
  {#if access.lost}<AccessDenied
      title="Administrator permission required"
      {onrecheck}
    >
      Your account lost administrator permission, so the settings of this page
      are hidden.
    </AccessDenied>{/if}

  {#if page === TOKEN}
    {#if !admin}
      {#if !access.lost}<p>
          Only an administrator can see and change the Tailscale token.
        </p>{/if}
    {:else if data.token}
      <TailscaleToken
        token={data.token}
        keys={tokenKeys}
        onchanged={data.acceptToken}
      />
    {:else}{@render loading()}{/if}
  {:else if !data.nodes}
    {@render loading()}
  {:else if page === "" || page === NEW}
    {#if page === "" && data.nodes.length}
      <VirtualNodeList
        nodes={data.nodes}
        names={admin ? (data.names ?? []) : []}
        showAddresses={admin}
        canAdd={canChange}
        paused={snapshot?.transmissions_paused}
        {onrecheck}
        {onnavigate}
      />
    {:else}
      {#if page === ""}<p>
          The app connects to BunnyUI, so both can use your radio.
        </p>
        {#if data.token && !data.token.stored}<p>
            A name that works away from home needs a Tailscale token.
          </p>
          {@render link(
            `${PHONE_HOME}/${TOKEN}`,
            "Add a Tailscale token",
          )}{/if}{/if}
      {@render editor()}
    {/if}
    {#if page === "" && data.token}
      {const problem = $derived(tokenProblem(data.token, Date.now()))}
      {#if problem}<Notice title="Tailscale token">
          <p>{problem}</p>
          {@render link(`${PHONE_HOME}/${TOKEN}`, tokenAction(data.token))}
        </Notice>{/if}
      {#if formId === null && (data.nodes.length || data.token.revision)}
        <Advanced
          label="Advanced: Tailscale"
          bind:open={() => opened[page] ?? false, (on) => (opened[page] = on)}
        >
          {@render tokenRow()}
        </Advanced>
      {/if}
    {/if}
  {:else if gone || !node}
    <p>This phone connection does not exist.</p>
    {@render link(PHONE_HOME, "Show your phone connections")}
  {:else if part === "settings"}
    {@render editor()}
  {:else if !part}
    {@render permissionHint()}
    <VirtualNodePage
      {node}
      names={data.names}
      {canChange}
      {canEnable}
      showAddresses={admin}
      paused={snapshot?.transmissions_paused}
      {onrecheck}
      unsaved={forms[node.id] !== undefined &&
        isEdited(forms[node.id] as VirtualNodeForm)}
      disabled={working}
      onaction={(action) => choose(node, action)}
      {onnavigate}
    />
  {:else if !data.names}
    {@render loading()}
  {:else if part === "name"}
    {@render permissionHint()}
    <PublicationSection
      {node}
      {webName}
      names={data.names}
      token={data.token}
      {radio}
      keys={nameForms[node.id]?.keys}
      {canChange}
      {canEnable}
      permissionHintId={canChange && !canEnable
        ? "virtual-nodes-permission"
        : undefined}
      showNames={admin}
      onchanged={data.acceptName}
      {onnavigate}
    />
  {:else if nameForms[node.id]}
    <PublicationForm
      {node}
      names={data.names}
      token={data.token}
      {radio}
      bind:label={(nameForms[node.id] as NameForm).label}
      keys={(nameForms[node.id] as NameForm).keys}
      onadded={(next, text) => {
        const to = `${next.virtual_node_id}/name`;
        delete nameForms[next.virtual_node_id];
        data.acceptName(next);
        finish(`${to}/new`, to, text);
      }}
      onstale={() => data.acceptName()}
      onclose={() => {
        delete nameForms[id];
        onvisit(`${PHONE_HOME}/${id}/name`);
      }}
      {onnavigate}
    />
  {:else}
    <p>
      To add a name, your account must be an administrator that can send radio
      commands, and read and send messages.
    </p>
  {/if}
</div>

<VirtualNodeReview
  {asked}
  names={data.names}
  radio={asked ? radioName(asked.node.settings.source_id) : ""}
  pending={working}
  error={actionError}
  onconfirm={() => void act()}
  oncancel={() => {
    actionError = "";
    asked = null;
  }}
/>
