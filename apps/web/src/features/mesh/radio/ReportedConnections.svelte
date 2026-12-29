<script lang="ts">
  import { dateTime } from "../../../shared/format";
  import { isPlainClick } from "../../../shared/navigation";
  import LinkRow from "../../../ui/LinkRow.svelte";
  import { reportedConnections } from "../neighbor-evidence";
  import { longAgo, signalWords } from "../radio-words";
  import type { RadioToolProps } from "./tools";

  let { mesh, data, node, view, onvisit, frozen }: RadioToolProps = $props();
  const connections = $derived(reportedConnections(data.links, node.id));
  const radios = $derived(
    new Map(data.nodes.map((radio) => [radio.id, radio])),
  );
</script>

{#if connections.length}
  <p>{node.name} reported hearing these radios.</p>
  <ul class="link-rows">
    {#each connections as connection (connection.id)}
      {const radio = $derived(radios.get(connection.transmitter))}
      {const age = $derived(
        frozen
          ? dateTime(connection.observed_at)
          : longAgo(connection.observed_at, data.reference_time),
      )}
      <LinkRow
        title={radio?.name ?? "Radio outside this view"}
        detail={`${signalWords(connection.snr_db)} · ${age}${radio?.position ? "" : radio ? " · No position" : " · Outside this view"}`}
        href={mesh.selectionHref("map", "link", connection.id)}
        onnavigate={(event, href) => {
          if (!isPlainClick(event)) return;
          event.preventDefault();
          if (view === "map") mesh.select("link", connection.id);
          else onvisit(href);
        }}
      />
    {/each}
  </ul>
{:else}
  <p>No connections reported by {node.name} in this view.</p>
{/if}
