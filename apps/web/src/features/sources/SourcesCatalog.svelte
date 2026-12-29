<script lang="ts">
  import { sourceFacts } from "./facts";
  import SourceFacts from "./SourceFacts.svelte";
  import { type SourceItem, sourceKind } from "./source-item";
  import { sourceState } from "./states";

  type Health = NonNullable<SourceItem["source"]["health"]>;
  const AT = "2026-12-23T00:00:00Z";
  const EXAMPLES: Record<string, Partial<Health> | null> = {
    Connected: { state: "connected", traffic_received: 15 },
    "Radio does not answer": {
      state: "upstream_unavailable",
      failure_detected_at: "2026-12-23T00:01:00Z",
    },
    "Checking the radio": { state: "handshake" },
    "Radio time does not fit": {
      state: "limited",
      code: "radio_time_untrusted",
    },
    "Packet log is empty": { state: "limited", code: "packet_log_unobserved" },
    "Another radio answered": {
      state: "failed",
      code: "radio_identity_mismatch",
    },
    "No report": { state: "unknown", code: "collector_heartbeat_missing" },
    "Turned off": null,
  };
  const KINDS = ["Meshtastic", "MeshCore repeater", "MQTT server"] as const;

  let kind = $state<(typeof KINDS)[number]>("Meshtastic");
  let example = $state("Connected");

  const health = $derived<Health>({
    note: "Fictional report. No radio is contacted.",
    radio_node_id: "!1234abcd",
    radio_firmware: "2.8.0-fixture",
    received: 18,
    decoded: 16,
    opaque: 2,
    last_received_at: AT,
    radio_verified_at: AT,
    slow_operations: 4,
    last_operation_seconds: 0,
    demotion_counts: { reception_time_untrusted: 2 },
    ...EXAMPLES[example],
  });
  const common = $derived({
    name: "North ridge",
    network_id: "catalog",
    enabled: EXAMPLES[example] !== null,
  });
  const item = $derived.by<SourceItem>(() => {
    const base = { id: "catalog-source", revision: 7, health };
    const radio = {
      ...common,
      transport: "tcp",
      endpoint: "radio.example.invalid",
    } as const;
    if (kind === "MQTT server")
      return {
        kind: "server",
        source: {
          ...base,
          client_id: "bunnyui-catalog",
          credentials_set: true,
          settings: {
            ...common,
            hostname: "mqtt.example.invalid",
            topics: ["msh/EU_868/2/e/#"],
          },
        },
      };
    return kind === "MeshCore repeater"
      ? {
          kind: "meshcore",
          source: {
            ...base,
            settings: {
              ...radio,
              source_type: "repeater_log",
              expected_public_key: "4a9f".repeat(16),
            },
          },
        }
      : {
          kind: "meshtastic",
          source: {
            ...base,
            settings: { ...radio, expected_node_id: "!1234abcd" },
          },
        };
  });
  const now = $derived(sourceState(item));
</script>

<div class="page-column">
  <div class="ui-field">
    <label for="catalog-source-kind">Kind of connection</label><select
      id="catalog-source-kind"
      bind:value={kind}
    >
      {#each KINDS as value (value)}<option>{value}</option>{/each}
    </select>
  </div>
  <div class="ui-field">
    <label for="catalog-source-state">Reported state</label><select
      id="catalog-source-state"
      bind:value={example}
    >
      {#each Object.keys(EXAMPLES) as value (value)}<option>
          {value}
        </option>{/each}
    </select>
  </div>
  <div data-testid="catalog-source">
    <p class="metadata">{sourceKind(item)}</p>
    <strong role="status">{now.label}</strong>
    <p>{now.text}</p>
  </div>
  <SourceFacts groups={sourceFacts(item, "Fictional mesh")} />
</div>
