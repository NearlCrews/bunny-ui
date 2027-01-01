<script lang="ts">
  import { onDestroy, onMount, tick } from "svelte";
  import { errorMessage, isUnauthorized } from "../../shared/api";
  import { commandCapabilities } from "../../shared/command-reach";
  import { dateTime } from "../../shared/format";
  import FactRows from "../../ui/FactRows.svelte";
  import { messagesApi } from "../../shared/messages-api";
  import { withRetry } from "../../shared/with-retry";
  import Button from "../../ui/Button.svelte";
  import type { PacketView } from "./packets/packet-view.svelte";
  import type { RequestChannel } from "./request-channel";
  import type { MeshState } from "./mesh-state.svelte";
  import NotOnMap from "./NotOnMap.svelte";
  import OutsideNotice from "./OutsideNotice.svelte";
  import type { MeshView } from "./query";
  import RadioMore from "./radio/RadioMore.svelte";
  import {
    batteryWords,
    connectionWords,
    heardBefore,
    longAgo,
    whenWords,
  } from "./radio-words";
  import type { Workspace, WorkspaceNode } from "./types";

  let {
    mesh,
    packets,
    data,
    view,
    node,
    frozen,
    canManage,
    canSend,
    canCommand,
    detailsOpen = $bindable(false),
    onvisit,
    onexplain,
    onconversation,
    onexpired,
  }: {
    mesh: MeshState;
    packets: PacketView;
    data: Workspace;
    view: MeshView;
    node: WorkspaceNode;
    frozen: boolean;
    canManage: boolean;
    canSend: boolean;
    canCommand: boolean;
    detailsOpen?: boolean;
    onvisit: (href: string) => void;
    onexplain?: (() => void) | undefined;
    onconversation: (id: string) => void;
    onexpired: () => void;
  } = $props();

  let opening = $state(false);
  let error = $state("");
  let starting = $state(false);
  let chooseTrace = $state(false);
  const loadTraceChoices = () =>
    withRetry(() => import("./packets/TraceChoices.svelte"));
  let traceError = $state("");
  let heading: HTMLHeadingElement;
  onMount(() => mesh.focusRadioHeading(node.id, heading));
  let left = false;
  onDestroy(() => {
    left = true;
  });

  const now = $derived(data.reference_time);
  const look = $derived(mesh.looks.get(node.id) ?? null);
  /** The person's radio that can reach this one. Only Meshtastic can send. */
  const radio = $derived.by(() => {
    if (node.protocol !== "meshtastic" || node.own_source_id) return undefined;
    const own = data.nodes.filter(
      (item) =>
        item.own_source_id &&
        item.protocol === "meshtastic" &&
        item.network_id === node.network_id,
    );
    const connected = new Set(
      data.sources.flatMap(({ id, state }) =>
        state === "connected" ? id : [],
      ),
    );
    return (
      own.find((item) => connected.has(item.own_source_id ?? "")) ?? own[0]
    );
  });
  /** What a pause of the map holds back here. */
  const held = $derived(
    mesh.paused
      ? [
          ...(canManage ? ["change Watch"] : []),
          ...(canCommand && radio ? ["send a traceroute"] : []),
        ].join(" or ")
      : "",
  );
  /** A radio that was heard only over MQTT lately can still be in reach. The server knows. */
  const unsure = $derived(
    canCommand &&
      radio &&
      node.heard_via !== "direct" &&
      node.heard_via !== "indirect"
      ? node.id
      : "",
  );
  let checked = $state.raw({ node: "", mqtt: false });
  const overMqtt = $derived(
    unsure !== "" &&
      (checked.node === unsure ? checked.mqtt : node.heard_via === "internet"),
  );
  $effect(() => {
    const id = unsure;
    if (!id) return;
    const controller = new AbortController();
    commandCapabilities(id, controller.signal)
      .then(({ mqtt_only }) => {
        if (!controller.signal.aborted) checked = { node: id, mqtt: mqtt_only };
      })
      .catch((failure: unknown) => {
        // Without an answer the label follows how the radio was last heard.
        if (!controller.signal.aborted && isUnauthorized(failure)) onexpired();
      });
    return () => controller.abort();
  });
  const sender = $derived((canSend && radio?.own_source_id) || null);
  const trace = $derived(
    packets.trace?.target === node.id ? packets.trace : null,
  );
  const heard = $derived(
    !node.last_heard
      ? "Not in this period"
      : whenWords(node.last_heard, now, frozen),
  );
  const oldPosition = $derived(
    node.position?.freshness === "stale" ? node.position.observed_at : null,
  );

  const facts = $derived([
    {
      name: "Last heard",
      value: heard,
      title: node.last_heard ? dateTime(node.last_heard) : undefined,
    },
    {
      name: "Battery",
      value: batteryWords(node, now, frozen),
      look: look?.battery,
    },
    {
      name: "Connection",
      value: heardBefore(data, node, frozen) ?? connectionWords(node),
    },
    ...(oldPosition
      ? [
          {
            name: "Place on the map",
            value: `From ${frozen ? whenWords(oldPosition, now, true) : longAgo(oldPosition, now).toLowerCase()}`,
          },
        ]
      : []),
  ]);

  function askRoute(): void {
    if (!starting && canCommand && !mesh.paused && !mesh.outside)
      chooseTrace = true;
  }

  async function closeTraceChoices(): Promise<void> {
    chooseTrace = false;
    await tick();
    if (!left && document.activeElement === document.body)
      document.querySelector<HTMLElement>("[data-trace-opener]")?.focus();
  }

  async function sendTrace(
    source: string,
    channel: RequestChannel,
    epoch: string,
  ): Promise<void> {
    if (starting || !canCommand || mesh.paused || mesh.outside) return;
    chooseTrace = false;
    starting = true;
    traceError = "";
    try {
      await packets.startTrace({
        target: node.id,
        sender:
          data.nodes.find((item) => item.own_source_id === source)?.id ?? null,
        source,
        channel,
        epoch,
        allowed: () => !left && canCommand && !mesh.paused && !mesh.outside,
        onexpired,
      });
    } catch {
      traceError = "This part of BunnyUI could not load. Reload the page.";
    } finally {
      starting = false;
    }
  }

  async function write(sourceId: string): Promise<void> {
    if (opening) return;
    opening = true;
    error = "";
    try {
      const conversation = await messagesApi.open(sourceId, node.id);
      // A person who went elsewhere in the meantime stays there.
      if (!left) onconversation(conversation.id);
    } catch (failure) {
      if (isUnauthorized(failure)) onexpired();
      else error = errorMessage(failure);
    } finally {
      opening = false;
    }
  }
</script>

<h1 id="mesh-inspector-heading" tabindex="-1" bind:this={heading}>
  <bdi>{node.name}</bdi>
</h1>
{#if mesh.outside}<OutsideNotice {mesh} />{/if}
{#if look}<p class="radio-look">
    <span aria-hidden="true">!</span>
    {look.text}
  </p>{/if}
{#if sender || canManage}
  <div class="radio-actions">
    {#if sender}<Button
        variant="primary"
        pending={opening}
        onclick={() => void write(sender)}
      >
        Message
      </Button>{/if}
    {#if canManage}<Button
        onclick={() => void mesh.watch()}
        pending={mesh.pending}
        disabled={mesh.paused || mesh.outside}
      >
        {node.watched ? "Stop watching" : "Watch"}
      </Button>{/if}
  </div>
{/if}
<p class="action-status" role="status">
  {error || mesh.actionStatus}
  {#if held}Resume the map before you {held}.{/if}
</p>
<FactRows {facts} />
{#if mesh.unplaced?.id === node.id}<NotOnMap {mesh} />{/if}
{#if canCommand && radio}
  {#if trace && packets.TraceRoute}
    {#key trace}
      <packets.TraceRoute
        {mesh}
        {trace}
        name={node.name}
        canTurnOn={canManage}
        {onexpired}
        pending={starting}
        onagain={askRoute}
      />
    {/key}
  {:else}
    <p>
      <Button
        pending={starting}
        disabled={mesh.paused || mesh.outside}
        data-trace-opener
        onclick={askRoute}
      >
        Send traceroute over {overMqtt ? "MQTT" : "radio"}
      </Button>
    </p>
  {/if}
  {#if chooseTrace && radio.own_source_id}
    {#await loadTraceChoices()}
      <p class="action-status" role="status">Loading traceroute choices…</p>
    {:then { default: TraceChoices }}
      <TraceChoices
        target={node.id}
        initialSource={radio.own_source_id}
        {canManage}
        blocked={mesh.paused || mesh.outside || !canCommand}
        {onexpired}
        onsend={(source, channel, epoch) =>
          void sendTrace(source, channel, epoch)}
        oncancel={() => void closeTraceChoices()}
      />
    {:catch}
      <p class="field-error" role="alert">
        Traceroute choices could not load. Reload the page.
      </p>
    {/await}
  {/if}
  {#if traceError}<p class="field-error" role="alert">{traceError}</p>{/if}
{/if}
<RadioMore {mesh} {view} {onvisit} {node} bind:open={detailsOpen} {onexplain} />
