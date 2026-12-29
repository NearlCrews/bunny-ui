<script lang="ts">
  import { onDestroy, untrack } from "svelte";
  import { keepFocus, pageHeading } from "../../shared/focus";
  import type { Network } from "../../shared/sources-api";
  import Advanced from "../../ui/Advanced.svelte";
  import Button from "../../ui/Button.svelte";
  import DeleteConnection from "./DeleteConnection.svelte";
  import { sourceFacts } from "./facts";
  import FreeRadioDialog from "./FreeRadioDialog.svelte";
  import { type RadioBody, takesRadio } from "./radio-form";
  import { SaveTracker } from "./save";
  import ServerTools from "./ServerTools.svelte";
  import { sourceError } from "./source-errors";
  import {
    type SourceBody,
    type SourceItem,
    sourceKind,
    turned,
    writeSource,
  } from "./source-item";
  import SourceFacts from "./SourceFacts.svelte";
  import { sourceState } from "./states";

  let {
    item,
    networks,
    status = "",
    onsaved,
    ondeleted,
    onstale,
    onedit,
  }: {
    item: SourceItem;
    networks: Network[];
    /** What the last change did. */
    status?: string;
    onsaved: (
      id: string,
      revision: number,
      body: SourceBody,
      status: string,
    ) => void;
    ondeleted: (id: string) => void;
    /** The page shows old settings. */
    onstale: () => void;
    onedit: () => void;
  } = $props();

  const source = $derived(item.source);
  const now = $derived(sourceState(item));
  const enabled = $derived(source.settings.enabled ?? false);
  const network = $derived(
    networks.find(({ id }) => id === source.settings.network_id)?.name ??
      source.settings.network_id,
  );
  const what = $derived(item.kind === "server" ? "server" : "radio");
  let open = $state(false);
  let asking = $state(false);
  let working = $state(false);
  let error = $state("");
  /** What a change without an answer asked for. */
  let unsure = $state<boolean | null>(null);
  let confirmed = $state("");
  const tracker = new SaveTracker<SourceBody>();
  const controller = new AbortController();
  onDestroy(() => controller.abort());

  const outcome = (on: boolean): string =>
    on ? "Turned on." : "Turned off. BunnyUI keeps what it already heard.";

  // The advice to try again would undo a change that did arrive.
  $effect(() => {
    if (unsure === null || unsure !== enabled) return;
    const on = unsure;
    untrack(() => {
      unsure = null;
      error = "";
      confirmed = outcome(on);
      tracker.reset();
    });
  });

  function turn(on: boolean): void {
    if (working) return;
    if (
      item.kind !== "server" &&
      takesRadio(turned(item, on) as RadioBody, item.source)
    )
      asking = true;
    else void keepFocus(() => store(on), [pageHeading]);
  }

  async function store(on: boolean): Promise<void> {
    working = true;
    error = confirmed = "";
    unsure = null;
    // The person can change their mind after an answer that got lost.
    const lost = tracker.pending?.body;
    if (lost && (lost.enabled !== on || lost.revision !== source.revision))
      tracker.reset();
    const attempt = tracker.prepare(source.id, turned(item, on));
    try {
      const saved = await writeSource(item.kind, attempt, controller.signal);
      if (controller.signal.aborted) return;
      tracker.reset();
      onsaved(saved.id, saved.revision, attempt.body, outcome(on));
    } catch (failure) {
      if (controller.signal.aborted) return;
      const result = tracker.fail(attempt, failure);
      if (result === "uncertain") unsure = on;
      error =
        result === "uncertain"
          ? "BunnyUI could not confirm the change. Try the switch again."
          : result === "conflict"
            ? "Someone else changed this in the meantime. These are the current settings."
            : sourceError(failure);
      if (result !== "rejected") onstale();
    } finally {
      if (!controller.signal.aborted) working = false;
    }
  }
</script>

<div>
  <h1 id="page-heading" tabindex="-1"><bdi>{source.settings.name}</bdi></h1>
  <p class="metadata">{sourceKind(item)}</p>
</div>
<div data-testid="source-state">
  <strong>{now.label}</strong>
  <p>{now.text}</p>
</div>
<label class="ui-switch">
  <strong>
    {item.kind === "server" ? "Listen to this server" : "Use this radio"}
  </strong>
  <input
    type="checkbox"
    role="switch"
    checked={enabled}
    aria-busy={working || undefined}
    aria-describedby={item.kind === "meshtastic"
      ? "source-switch-hint"
      : undefined}
    onchange={({ currentTarget }) => {
      const on = currentTarget.checked;
      // The switch follows the server.
      currentTarget.checked = enabled;
      turn(on);
    }}
  />
</label>
{#if item.kind === "meshtastic"}<p class="field-hint" id="source-switch-hint">
    When this is off, BunnyUI does not hear or send with it, and phone apps
    cannot use it.
  </p>{/if}
<p class="field-error" role="alert">{error}</p>
<p class="action-status" role="status">{confirmed || status}</p>
<div class="actions">
  <Button onclick={onedit} disabled={working}>Change settings</Button>
</div>
<Advanced
  label={item.kind === "server"
    ? "Advanced: test the server, watch a radio, and details"
    : "Advanced: details and counts"}
  bind:open
>
  {#if open}
    {#if item.kind === "server"}
      {#key `${source.id} ${source.revision}`}
        <ServerTools source={item.source} />
      {/key}
    {/if}
    <SourceFacts groups={sourceFacts(item, network)} />
  {/if}
</Advanced>
<div class="actions">
  <DeleteConnection
    id={source.id}
    revision={source.revision}
    name={source.settings.name}
    {what}
    disabled={working}
    {ondeleted}
    {onstale}
  />
</div>
{#if item.kind !== "server"}
  <FreeRadioDialog
    open={asking}
    transport={item.source.settings.transport}
    action="Turn on"
    onconfirm={() => {
      asking = false;
      void keepFocus(() => store(true), [pageHeading]);
    }}
    oncancel={() => {
      asking = false;
    }}
  />
{/if}
