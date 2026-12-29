<script lang="ts">
  import { dateTime } from "../../shared/format";
  import type { VirtualNode } from "../../shared/virtual-nodes-api";
  import Advanced from "../../ui/Advanced.svelte";
  import Button from "../../ui/Button.svelte";
  import FactGrid from "../../ui/FactGrid.svelte";
  import TableRegion from "../../ui/TableRegion.svelte";
  import { appFacts, nodeFacts, requestLabel } from "./virtual-nodes";

  let {
    node,
    canChange,
    showAddresses,
    disabled = false,
    onaction,
  }: {
    node: VirtualNode;
    canChange: boolean;
    showAddresses: boolean;
    disabled?: boolean;
    onaction: (action: "allow" | "delete") => void;
  } = $props();
  const uid = $props.id();
  const settings = $derived(node.settings);
  const apps = $derived(appFacts(node, showAddresses));
  const refusals = $derived(node.status?.refusals ?? []);
</script>

<Advanced
  label={canChange
    ? "Advanced: apps, details, and deleting"
    : "Advanced: apps and details"}
>
  <FactGrid facts={nodeFacts(node, showAddresses)} />
  {#if apps.length}
    <section class="page-column" aria-labelledby={`${uid}-apps`}>
      <h2 id={`${uid}-apps`}>Connected apps</h2>
      <FactGrid facts={apps} />
    </section>
  {/if}
  {#if refusals.length}
    <section class="page-column" aria-labelledby={`${uid}-refused`}>
      <h2 id={`${uid}-refused`}>Refused requests</h2>
      <TableRegion label={`Requests that ${settings.name} refused`}>
        <table>
          <thead>
            <tr>
              <th scope="col">Request</th>
              <th scope="col">Times</th>
              <th scope="col">Last</th>
            </tr>
          </thead>
          <tbody>
            {#each refusals as item (item.kind)}<tr>
                <td>{requestLabel(item.kind)}</td>
                <td>{item.count.toLocaleString("en-US")}</td>
                <td>{dateTime(item.last_at)}</td>
              </tr>{/each}
          </tbody>
        </table>
      </TableRegion>
    </section>
  {/if}
  {#if canChange}
    {#if !settings.enabled}
      <div class="actions">
        <Button variant="danger" {disabled} onclick={() => onaction("delete")}>
          Delete this connection
        </Button>
      </div>
    {:else}
      {#if !node.administration_until && !settings.target_node_id && settings.can_send !== false}
        <section class="page-column" aria-labelledby={`${uid}-allow`}>
          <h2 id={`${uid}-allow`}>Radio settings</h2>
          <p>
            Every app that connects could change your radio, so BunnyUI refuses
            changes of its settings. When you want to change some in the app,
            allow it here. It ends by itself after 1 hour.
          </p>
          <div class="actions">
            <Button {disabled} onclick={() => onaction("allow")}>
              Allow settings changes for 1 hour
            </Button>
          </div>
        </section>
      {/if}
      <p class="metadata">To delete this connection, turn it off first.</p>
    {/if}
  {/if}
</Advanced>
