<script lang="ts">
  import { onDestroy, onMount, untrack } from "svelte";
  import { isMqttHop, settledLinks } from "../../../rendering/scene";
  import {
    dateTime,
    protocolName,
    signal as signalLabel,
    evidenceLabel,
  } from "../../../shared/format";
  import {
    identityNoteLabel,
    identityStateLabel,
    ingestClassLabel,
  } from "../../../shared/record-labels";
  import { nodeApi, type NodeData } from "../../../shared/node-api";
  import {
    LIVE_BACKGROUND_DELAY,
    onRefreshRequested,
    PendingRefresh,
  } from "../../../shared/pending-refresh";
  import {
    formatTelemetryMetric,
    telemetryNameLabel,
  } from "../../../shared/telemetry-format";
  import { liveUnits } from "../../../shared/unit-choice";
  import Button from "../../../ui/Button.svelte";
  import FactGrid from "../../../ui/FactGrid.svelte";
  import { freshnessLabel, resolveNodeDisplay, telemetryTime } from "../labels";
  import { PageRead, readOrNull } from "./page-state.svelte";
  import type { RadioToolProps } from "./tools";

  /** The Links page has the rest. */
  const SHOWN_LINKS = 30;

  let { mesh, data, node, onexpired }: RadioToolProps = $props();

  let details = $state.raw<NodeData | null>(null);
  const read = new PageRead(() => onexpired());
  const nodesById = $derived(
    new Map(data.nodes.map((item) => [item.id, item])),
  );
  const nameOf = (id: string): string => resolveNodeDisplay(id, nodesById).name;
  const sourceName = (id: string): string =>
    data.sources.find((item) => item.id === id)?.name ?? id;
  const links = $derived(
    settledLinks(data.links).filter((item) =>
      [item.transmitter, item.receiver, item.reporter].includes(node.id),
    ),
  );
  const range = $derived(
    mesh.outside ? (mesh.selectionRange ?? data.range) : data.range,
  );

  const scheduler = new PendingRefresh(
    ({ reason }) =>
      read.run(async (signal) => {
        const result = await readOrNull(nodeApi.data(node.id, signal));
        if (!signal.aborted) details = result;
      }, reason !== "explicit"),
    { backgroundDelay: LIVE_BACKGROUND_DELAY },
  );
  onMount(() => {
    scheduler.triggerExplicit();
    // The cursor covers new observations. After a new sign-in, the same cursor
    // has to be read again.
    return onRefreshRequested((purpose) => {
      if (purpose === "authentication") scheduler.triggerExplicit();
    });
  });
  onDestroy(() => scheduler.dispose());
  let lastCursor = untrack(() => data.cursor);
  $effect(() => {
    if (data.cursor === lastCursor) return;
    lastCursor = data.cursor;
    untrack(() => scheduler.triggerBackground());
  });

  const facts = $derived<[string, string][]>([
    ["ID", details?.native_id ?? node.native_id ?? "Unknown"],
    ["Type", protocolName(node.protocol)],
    ["Last heard", node.last_heard ? dateTime(node.last_heard) : "Not heard"],
    ["Age", freshnessLabel(node.freshness)],
    ["Period", `${dateTime(range.since)} to ${dateTime(range.until)}`],
    ["First heard through", sourceName(node.source_id)],
    [
      "Identity",
      details ? identityStateLabel(details.identity_state) : "Unknown",
    ],
    [
      "Newest information",
      details ? dateTime(details.latest_metadata_at) : "Unknown",
    ],
    ["Mesh", node.network_id],
    ["BunnyUI ID", node.id],
  ]);
</script>

<FactGrid {facts} />
{#if node.context_only}<p class="metadata">
    Your filters leave this radio out. It is here because a link leads to it.
  </p>{/if}
{#if details?.notes.length}
  <ul class="plain-rows">
    {#each details.notes as note, index (`${note}:${index}`)}<li title={note}>
        {identityNoteLabel(note)}
      </li>{/each}
  </ul>
{/if}
<section aria-labelledby="radio-readings">
  <h2 id="radio-readings">Newest readings</h2>
  <p class="action-status" role="status">
    {read.loading ? "Loading the readings…" : ""}
  </p>
  {#if read.error}
    <p class="field-error" role="alert">{read.error}</p>
    <p>
      <Button onclick={() => scheduler.triggerExplicit()}>Try again</Button>
    </p>
  {/if}
  {#if details?.telemetry.length}
    <dl class="fact-grid">
      {#each details.telemetry as metric, index (`${metric.name}:${metric.source_id}:${index}`)}
        {const formatted = $derived(formatTelemetryMetric(metric, liveUnits()))}
        <div data-metric-name={metric.name}>
          <dt title={metric.name}>{telemetryNameLabel(metric.name)}</dt>
          <dd>
            {formatted.display}
            {#if formatted.detail}<span class="metadata">
                {formatted.detail}
              </span>{/if}
            <span class="metadata">
              {telemetryTime(metric)}, {metric.ingest_class
                ? `${ingestClassLabel(metric.ingest_class)}, `
                : ""}<bdi>{sourceName(metric.source_id)}</bdi>
            </span>
          </dd>
        </div>
      {/each}
    </dl>
  {:else if !read.loading && !read.error}
    <p class="metadata">BunnyUI has no readings from this radio.</p>
  {/if}
</section>
<section aria-labelledby="radio-links">
  <h2 id="radio-links">Who hears whom</h2>
  {#if links.length}
    <ul class="radio-rows">
      {#each links.slice(0, SHOWN_LINKS) as link (link.id)}
        <li>
          <button
            type="button"
            class="radio-row"
            onclick={() => mesh.select("link", link.id)}
          >
            <strong>
              {#if isMqttHop(link)}<bdi>{nameOf(link.transmitter)}</bdi> to
                <bdi>{nameOf(link.receiver)}</bdi>, over MQTT{:else}<bdi>
                  {nameOf(link.receiver)}
                </bdi>
                hears <bdi>{nameOf(link.transmitter)}</bdi>{/if}
            </strong>
            <span class="metadata">{evidenceLabel(link.evidence)}</span>
            {#if !isMqttHop(link)}<span class="radio-row-value">
                {signalLabel(link.snr_db)}
              </span>{/if}
          </button>
        </li>
      {/each}
    </ul>
    {#if links.length > SHOWN_LINKS}<p class="metadata">
        These are the first {SHOWN_LINKS}. The Links page has all of them.
      </p>{/if}
  {:else}
    <p class="metadata">
      BunnyUI does not know which radios hear this one in this period.
    </p>
  {/if}
</section>
