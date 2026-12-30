<script lang="ts">
  import type { FleetRadio } from "../../../../../contracts/foundation-client/types.gen";
  import { protocolName } from "../../shared/format";
  import Advanced from "../../ui/Advanced.svelte";
  import FactRows from "../../ui/FactRows.svelte";
  import { firmwareLabel, pathLabel, reportedTime } from "./facts";
  let {
    radio,
    protectedFacts,
  }: { radio: FleetRadio; protectedFacts: boolean } = $props();
</script>

<FactRows
  facts={[
    { name: "Protocol", value: protocolName(radio.protocol) },
    { name: "Mesh group", value: radio.network_id },
    {
      name: radio.native_id ? "Radio ID" : "BunnyUI ID",
      value: radio.native_id ?? radio.id,
    },
    { name: "Last heard", value: reportedTime(radio.last_heard_at) },
    { name: "Firmware", value: firmwareLabel(radio) },
    ...(protectedFacts
      ? []
      : [{ name: "Management", value: "Observation only" }]),
  ]}
/>
<h2>Connections and observations</h2>
<ul>
  {#each radio.sources as source (source)}
    <li>
      <bdi>{pathLabel(source)}</bdi><span class="metadata">
        {source.kind === "connection" ? "Identity reported" : "Last observed"}: {reportedTime(
          source.reported_at,
        )}
      </span>
    </li>
  {:else}<li>No connection recorded.</li>{/each}
</ul>
{#if radio.firmware_reports.length}
  <Advanced label="Firmware reports">
    <ul>
      {#each radio.firmware_reports as report, i (i)}
        <li>
          <bdi>{report.version}</bdi> via
          <bdi>
            {radio.sources.find((s) => s.source_id === report.source_id)
              ?.source_name ?? report.source_id}
          </bdi><span class="metadata">
            Reported: {reportedTime(report.reported_at)}
          </span>
        </li>
      {/each}
    </ul>
  </Advanced>
{/if}
