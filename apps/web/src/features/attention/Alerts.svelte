<script lang="ts">
  import { onDestroy, untrack } from "svelte";
  import { errorMessage, isUnauthorized, MutationKey } from "../../shared/api";
  import type { AttentionState } from "../../shared/attention.svelte";
  import { keepFocus, pageHeading } from "../../shared/focus";
  import { dateTime, shortTime } from "../../shared/format";
  import {
    type Alert,
    type AlertInput,
    type Alerts,
    type AttentionItem,
    rulesApi,
  } from "../../shared/rules-api";
  import { chosenRadio, radioChoices } from "../../shared/radio-choice";
  import type { Snapshot } from "../../shared/types";
  import AccessDenied from "../../ui/AccessDenied.svelte";
  import Button from "../../ui/Button.svelte";
  import Notice from "../../ui/Notice.svelte";
  import RadioField from "../../ui/RadioField.svelte";

  const PAGE = "/settings/alerts";

  let {
    attention,
    adding,
    snapshot,
    canManage,
    canObserve,
    onnavigate,
    onvisit,
    onselect,
    onexpired,
    onrecheck,
  }: {
    attention: AttentionState;
    /** The page that makes an alert, instead of the list. */
    adding: boolean;
    snapshot: Snapshot | null;
    canManage: boolean;
    canObserve: boolean;
    onnavigate: (event: MouseEvent, path: string) => void;
    onvisit: (path: string) => void;
    onselect: (kind: "node", id: string, tool?: "key") => void;
    onexpired: () => void;
    onrecheck: () => void;
  } = $props();

  const keys = new MutationKey();
  let alerts = $state.raw<Alerts | null>(null);
  let pending = $state("");
  let error = $state("");
  let readError = $state("");
  let reads = 0;
  let destroyed = false;
  let status = $state("");
  let radios = $state("mine");
  let event = $state("");
  /** What the person picked or typed for one radio. */
  let entry = $state("");
  let unknown = $state("");

  const current = $derived(canObserve ? attention.current : null);
  const denied = $derived(adding ? !canManage : !canObserve && !canManage);
  const loading = $derived(
    (canManage && !alerts && !readError) ||
      (!adding && canObserve && !current && !attention.failed),
  );
  const nodes = $derived(
    (snapshot?.nodes ?? []).filter((node) => node.protocol === "meshtastic"),
  );
  const events = $derived([
    ...(alerts?.messages ? [["message", "Sends a channel message"]] : []),
    ["quiet", "Goes quiet for 6 hours"],
    ["battery", "Battery drops below 20%"],
    ...(radios === "any"
      ? [["first_heard", "Is heard for the first time"]]
      : []),
  ]);
  /** Another radio can leave the chosen event without a meaning. */
  const chosen = $derived(
    events.find(([value]) => value === event)?.[0] ?? events[0]?.[0],
  );

  function explain(failure: unknown): string {
    if (!isUnauthorized(failure)) return errorMessage(failure);
    onexpired();
    return "";
  }

  /** Another session, or the end of an outage, can change what the switches show. */
  async function read(): Promise<void> {
    const latest = ++reads;
    readError = "";
    try {
      const next = await rulesApi.alerts();
      if (destroyed || !canManage || latest !== reads) return;
      alerts = next;
    } catch (failure) {
      if (!destroyed && canManage && latest === reads)
        readError = explain(failure);
    }
  }

  /** Run one change at a time, and show what the server holds after it. */
  async function change(id: string, work: () => Promise<Alerts>, done = "") {
    if (!canManage || pending) return;
    pending = id;
    status = error = "";
    // A read that started earlier would show the state before the change.
    reads += 1;
    try {
      const next = await work();
      if (destroyed || !canManage) return;
      alerts = next;
      keys.reset();
      status = done;
      if (canObserve) attention.update();
    } catch (failure) {
      if (destroyed || !canManage) return;
      error = explain(failure);
      // Another session can change it first, so show what it is now.
      if (error) await read();
    } finally {
      if (!destroyed) pending = "";
    }
  }

  function toggle(alert: Alert, input: HTMLInputElement): void {
    const on = input.checked;
    // The switch follows the server.
    input.checked = !on;
    const step = !on
      ? "pause"
      : alert.status === "paused"
        ? "resume"
        : "enable";
    void change(alert.id, async () => {
      const key = keys.forBody([alert.id, step, alert.revision]);
      await rulesApi.change(alert.id, step, alert.revision, key);
      return rulesApi.alerts();
    });
  }

  function answer(accept: boolean): void {
    void keepFocus(
      () =>
        change(
          "offer",
          () => rulesApi.answerOffer(accept, keys.forBody(accept)),
          accept ? "Alerts are on" : "Alerts stay off",
        ),
      [pageHeading],
    );
  }

  async function add(submit: SubmitEvent): Promise<void> {
    submit.preventDefault();
    const node =
      radios === "one" ? chosenRadio(radioChoices(nodes), entry) : undefined;
    if (radios === "one" && !node) {
      unknown = "Choose a radio from the list.";
      document.getElementById("alert-radio")?.focus();
      return;
    }
    const body = {
      radios,
      event: chosen,
      node_id: node?.id ?? null,
    } as AlertInput;
    await change(
      "add",
      () => rulesApi.addAlert(body, keys.forBody(body)),
      "Alert added",
    );
    if (!destroyed && canManage && adding && status) onvisit(PAGE);
  }

  /** Where a person can do something about it. */
  function place(item: AttentionItem): [path: string, text: string] | null {
    if (item.kind === "storage") return ["/settings/storage", "Open storage"];
    if (item.source_id) return ["/sources", "Open connections"];
    if (!canManage || item.node_id || item.kind === "identity") return null;
    return [item.rule_id ? `/rules/${item.rule_id}` : "/rules", "Open rule"];
  }

  $effect(() => {
    // The list of what needs a look follows the live updates.
    void current;
    if (canManage && !untrack(() => pending)) void read();
    else if (!canManage) {
      reads += 1;
      alerts = null;
      error = readError = status = "";
    }
  });
  onDestroy(() => {
    destroyed = true;
  });
</script>

{#snippet link([path, text]: [string, string], style = "ui-button")}
  <a class={style} href={path} onclick={(event) => onnavigate(event, path)}>
    {text}
  </a>
{/snippet}

<div class="page-column">
  <h1 id="page-heading" tabindex="-1">
    {adding ? "Tell me when" : "Alerts"}
  </h1>
  {#if denied}
    <AccessDenied {onrecheck}>
      {adding
        ? "This page needs an account that can add alerts."
        : "This page needs an account that can see radios or change rules and alerts."}
    </AccessDenied>
  {:else}
    <div role="status">
      {#if loading}<p class="metadata">Loading alerts…</p>{/if}
      {#if error}<p class="field-error">{error}</p>{/if}
      {#if !adding && status}<p>{status}</p>{/if}
    </div>
    {#if readError}
      <div class="actions">
        <p class="field-error" role="alert">{readError}</p>
        <Button
          aria-label="Try again to load alerts"
          onclick={() => void keepFocus(read, [pageHeading])}
        >
          Try again
        </Button>
      </div>
    {/if}
    {#if canObserve && attention.error}
      <div class="actions">
        <p class="field-error" role="alert">{attention.error}</p>
        {#if attention.failed}
          <Button
            aria-label="Try again to load notices"
            onclick={() => attention.update()}
          >
            Try again
          </Button>
        {/if}
      </div>
    {/if}
    {#if adding}
      {#if alerts}
        <form class="alert-choice" onsubmit={add}>
          <div class="ui-field">
            <label for="alert-radios">Which radio</label>
            <select id="alert-radios" bind:value={radios}>
              <option value="mine">My radio and those I watch</option>
              <option value="any">Any radio ({nodes.length})</option>
              <option value="one">One radio</option>
            </select>
          </div>
          {#if radios === "one"}<RadioField
              id="alert-radio"
              label="Radio"
              {nodes}
              bind:value={
                () => entry,
                (value) => {
                  entry = value;
                  unknown = "";
                }
              }
              error={unknown}
            />{/if}
          <div class="ui-field">
            <label for="alert-event">What you want to hear about</label>
            <select
              id="alert-event"
              value={chosen}
              onchange={({ currentTarget }) => (event = currentTarget.value)}
            >
              {#each events as [value, text] (value)}
                <option {value}>{text}</option>
              {/each}
            </select>
          </div>
          <Button variant="primary" type="submit" pending={pending === "add"}>
            Add this alert
          </Button>
        </form>
        <p class="field-hint">
          The alert appears in BunnyUI, not on your phone. {chosen === "quiet"
            ? "Your own radio never counts as quiet while it is connected."
            : ""}
        </p>
      {/if}
      {@render link(["/rules/new", "Open the full rule editor"], "text-link")}
    {:else}
      {#if current?.items.length}
        <ul class="attention-list" aria-label="Needs a look">
          {#each current.items as item (item.id)}
            {const target = $derived(place(item))}
            {const name = $derived(
              item.node_name ?? item.source_name ?? item.rule_name,
            )}
            <li data-severity={item.severity}>
              <strong>{item.title}</strong>
              {#if name}<bdi>{name}</bdi>{/if}
              <span class="metadata">
                {item.severity === "critical"
                  ? "Critical, "
                  : ""}{#if item.latest_at}<time
                    datetime={item.latest_at}
                    title={dateTime(item.latest_at)}
                  >
                    {shortTime(item.latest_at, new Date(), true)}
                  </time>{:else}Now{/if}{item.count > 1
                  ? `, ${item.count} times`
                  : ""}
              </span>
              <div class="actions">
                {#if item.node_id}
                  <Button
                    aria-label={`Open radio: ${name}`}
                    onclick={() =>
                      onselect(
                        "node",
                        item.node_id ?? "",
                        item.kind === "identity" ? "key" : undefined,
                      )}
                  >
                    Open radio
                  </Button>
                {:else if target}{@render link(target)}{/if}
                {#if item.can_acknowledge && canManage}
                  <Button
                    variant="quiet"
                    pending={attention.pending === item.id}
                    disabled={attention.pending !== ""}
                    aria-label={`Dismiss: ${item.title}${name ? `, ${name}` : ""}`}
                    onclick={() =>
                      keepFocus(() => attention.dismiss(item), [pageHeading])}
                  >
                    Dismiss
                  </Button>
                {/if}
              </div>
            </li>
          {/each}
        </ul>
        {#if current.total > current.items.length}
          <p class="metadata">
            {current.items.length} of {current.total} alerts.
          </p>
        {/if}
      {:else if current}
        <p class="metadata">Nothing needs a look.</p>
      {/if}
      {#if alerts}
        {#if alerts.offer}
          <Notice title="Alerts are ready">
            <p>
              BunnyUI can tell you about these. It sends nothing to your mesh.
            </p>
            <div class="actions">
              <Button
                variant="primary"
                pending={pending === "offer"}
                onclick={() => answer(true)}
              >
                Turn them on
              </Button>
              <Button disabled={pending !== ""} onclick={() => answer(false)}>
                Not now
              </Button>
            </div>
          </Notice>
        {/if}
        {#if alerts.items.length}
          <p class="alert-scope">
            These cover your own radio and those you watch, unless they say
            otherwise.
          </p>
          <ul class="link-rows" aria-label="Your alerts">
            {#each alerts.items as alert (alert.id)}
              <li>
                <label class="link-row ui-switch">
                  <span>
                    <strong>{alert.name}</strong>
                    <span class="metadata">
                      {[alert.detail, alert.network_name]
                        .filter(Boolean)
                        .join(" · ")}
                    </span>
                  </span>
                  <input
                    type="checkbox"
                    role="switch"
                    checked={alert.status === "enabled"}
                    aria-busy={pending === alert.id || undefined}
                    disabled={pending !== "" && pending !== alert.id}
                    onchange={({ currentTarget }) =>
                      toggle(alert, currentTarget)}
                  />
                </label>
              </li>
            {/each}
          </ul>
        {/if}
        {@render link(["/settings/alerts/new", "Make your own"])}
        {@render link(["/rules", "Change or delete an alert"], "text-link")}
      {/if}
    {/if}
  {/if}
</div>
