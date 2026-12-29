<script lang="ts">
  import type { Publication } from "../../shared/publications-api";
  import type {
    VirtualNode,
    VirtualNodeStatus,
  } from "../../shared/virtual-nodes-api";
  import PublishedName from "./PublishedName.svelte";
  import VirtualNodeList from "./VirtualNodeList.svelte";
  import VirtualNodePage from "./VirtualNodePage.svelte";

  const at = "2026-12-24T12:00:00Z";
  const listening: VirtualNodeStatus = {
    state: "listening",
    addresses: ["127.0.0.1:4403", "192.0.2.10:4403"],
    radio_ready: true,
    snapshot_at: at,
    sessions: [
      { id: "one", address: "192.0.2.21", connected_at: at, ready: true },
      { id: "two", address: "192.0.2.22", connected_at: at, ready: false },
    ],
    refusals: [{ kind: "set_config", count: 2, last_at: at }],
  };
  const examples: Record<string, Partial<VirtualNode>> = {
    "Two connected apps": { status: listening },
    "Radio not connected": { status: { ...listening, radio_ready: false } },
    "Port in use": { status: { state: "failed", code: "port_in_use" } },
    "Settings changes allowed": {
      status: listening,
      administration_until: "2026-12-24T13:00:00Z",
    },
    "Another radio through a gateway": {
      status: { ...listening, refusals: [] },
      settings: {
        name: "Fictional ridge",
        source_id: "radio",
        port: 4404,
        enabled: true,
        target_node_id: "!1234abcd",
      },
    },
    "Turned off": {
      settings: { name: "Fictional endpoint", source_id: "radio", port: 4403 },
    },
  };
  let example = $state("Two connected apps");
  const stay = (event: MouseEvent): void => event.preventDefault();
  const node = $derived<VirtualNode>({
    id: "catalog-virtual-node",
    revision: 1,
    settings: {
      name: "Fictional endpoint",
      source_id: "radio",
      port: 4403,
      enabled: true,
      lan: true,
    },
    ...examples[example],
  });

  const names: Record<string, Partial<Publication>> = {
    Published: { last_app_at: at },
    "No app yet": {},
    "Name conflict": {
      state: "name_conflict",
      status: {
        tailnet: "connected",
        full_name: "ht-fictional-1.example.ts.net",
        observed_at: at,
      },
    },
    "Waiting for a token": {
      state: "waiting_for_key",
      status: { code: "access_key_missing", observed_at: at },
    },
    "Removed in Tailscale": {
      state: "removed",
      status: { tailnet: "removed", observed_at: at },
    },
    "Radio changed": { state: "binding_changed", binding_changed: true },
    "Publisher not running": { state: "unavailable", status: {} },
    Deleting: { state: "retiring", retiring_since: at },
  };
  let nameExample = $state("Published");
  const name = $derived<Publication>({
    id: "catalog-name",
    revision: 1,
    virtual_node_id: "catalog-virtual-node",
    label: "ht-fictional",
    wanted: true,
    binding: { source_id: "radio", radio_node_id: "!1234abcd" },
    state: "published",
    status: {
      tailnet: "connected",
      full_name: "ht-fictional.example.ts.net",
      port_open: true,
      observed_at: at,
    },
    ...names[nameExample],
  });
</script>

<p>Local synthetic reference. No port is open and no app is connected.</p>
<div class="ui-field">
  <label for="catalog-virtual-node">Phone app example state</label>
  <select id="catalog-virtual-node" bind:value={example}>
    {#each Object.keys(examples) as name (name)}<option value={name}>
        {name}
      </option>{/each}
  </select>
</div>
<VirtualNodeList
  nodes={[node]}
  names={[]}
  showAddresses
  canAdd
  onrecheck={() => undefined}
  onnavigate={stay}
/>
<VirtualNodePage
  {node}
  names={[]}
  canChange
  canEnable
  showAddresses
  onaction={() => undefined}
  onrecheck={() => undefined}
  onnavigate={stay}
/>
<div class="ui-field">
  <label for="catalog-name">Tailscale name example state</label>
  <select id="catalog-name" bind:value={nameExample}>
    {#each Object.keys(names) as item (item)}<option value={item}>
        {item}
      </option>{/each}
  </select>
</div>
<PublishedName
  {name}
  virtualNodeOn
  canChange
  canEnable
  showNames
  changeHref="#catalog-name"
  tokenHref="#catalog-name"
  onaction={() => undefined}
  onnavigate={stay}
/>
