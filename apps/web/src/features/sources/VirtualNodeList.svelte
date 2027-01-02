<script lang="ts">
  import type { Publication } from "../../shared/publications-api";
  import type { VirtualNode } from "../../shared/virtual-nodes-api";
  import { turnOnSending } from "../../shared/sending";
  import LinkButton from "../../ui/LinkButton.svelte";
  import LinkRow from "../../ui/LinkRow.svelte";
  import SendingPaused from "../../ui/SendingPaused.svelte";
  import { phoneAddresses, PHONE_HOME, stateLine } from "./virtual-nodes";

  let {
    nodes,
    names,
    showAddresses,
    canAdd,
    paused = false,
    onrecheck,
    onnavigate,
  }: {
    nodes: readonly VirtualNode[];
    /** The names in Tailscale of every virtual node. */
    names: readonly Publication[];
    showAddresses: boolean;
    canAdd: boolean;
    /** Nothing can be sent now, which is also how a new installation starts. */
    paused?: boolean;
    /** Read the state of sending again. */
    onrecheck: () => void;
    onnavigate: (event: MouseEvent, href: string) => void;
  } = $props();
  const rows = $derived(
    nodes.map((node) => ({
      node,
      listening: node.status?.state === "listening",
      addresses: showAddresses
        ? phoneAddresses(node, names, location.hostname)
        : [],
    })),
  );
</script>

<p>
  {rows.some(({ addresses }) => addresses.length)
    ? "In the Meshtastic app, connect over the network to an address below."
    : "The app connects to BunnyUI, so both can use your radio."}
</p>
<ul class="link-rows" aria-label="Phone connections">
  {#each rows as { node, listening, addresses } (node.id)}
    <LinkRow
      title={node.settings.name}
      detail={stateLine(node, names)}
      href={`${PHONE_HOME}/${node.id}`}
      {onnavigate}
    >
      {#each addresses as { host, port } (`${host}:${port}`)}
        <span class="phone-address">
          <code>{host || "The address of this computer"}:{port}</code>
        </span>
      {:else}
        {#if listening}<span class="metadata">
            {showAddresses
              ? "Only for apps on the BunnyUI computer"
              : `Port ${node.settings.port}`}
          </span>{/if}
      {/each}
    </LinkRow>
  {/each}
</ul>
{#if paused}<SendingPaused
    consequence="Apps can only read."
    canTurnOn={canAdd}
    onchanged={onrecheck}
    onturnon={() => turnOnSending(onrecheck)}
  />{/if}
{#if canAdd}<div>
    <LinkButton href={`${PHONE_HOME}/new`} {onnavigate}>
      Add another connection
    </LinkButton>
  </div>{/if}
