<script lang="ts">
  import {
    evidenceLabel,
    protocolName,
    timeZoneName,
  } from "../../shared/format";
  import { toLocalInput } from "../../shared/time-input";
  import type { Option } from "../../shared/suggest";
  import PickField from "../../ui/PickField.svelte";
  import type { WorkspaceFilters } from "./query";
  import type { Workspace } from "./types";

  let {
    filters = $bindable(),
    data,
    error,
    errorId,
  }: {
    filters: WorkspaceFilters;
    data: Workspace;
    error: string;
    errorId: string;
  } = $props();

  const names = $derived(
    [
      ...new Map(
        data.nodes.map((node) => [node.name, node.native_id ?? ""]),
      ).entries(),
    ]
      .map(([name, id]): Option => [name, name, id === name ? "" : id])
      .sort(([a], [b]) => a.localeCompare(b)),
  );
  /** A list with one entry is no choice, unless a link already chose from it. */
  const choices = $derived(
    (
      [
        [
          "protocol",
          "Kind of radio",
          "Every kind",
          data.options.protocols.map((id) => [id, protocolName(id)]),
        ],
        [
          "network",
          "Mesh group",
          "Every group",
          data.options.networks.map((id) => [id, id]),
        ],
        [
          "source",
          "Received by",
          "Any of your radios and MQTT servers",
          data.options.sources.map(({ id, name }) => [id, name]),
        ],
      ] as const
    ).filter(([key, , , options]) => options.length > 1 || filters[key]),
  );
</script>

{#snippet choice(
  key: "protocol" | "network" | "source" | "evidence" | "watched",
  label: string,
  all: string,
  options: readonly (readonly string[])[],
)}
  <div class="ui-field">
    <label for={`mesh-${key}`}>{label}</label><select
      id={`mesh-${key}`}
      bind:value={filters[key]}
    >
      <option value="">{all}</option>
      {#each options as [value, name] (value)}<option {value}>
          {name}
        </option>{/each}
    </select>
  </div>
{/snippet}

{#snippet moment(key: "since" | "until", label: string)}
  <div class="ui-field">
    <label for={`mesh-${key}`}>
      {label} ({timeZoneName(data.range[key])})
    </label><input
      id={`mesh-${key}`}
      type="datetime-local"
      aria-invalid={error ? "true" : undefined}
      aria-describedby={error ? errorId : undefined}
      value={filters[key] || toLocalInput(data.range[key])}
      oninput={(event) => {
        filters[key] = event.currentTarget.value;
      }}
    />
  </div>
{/snippet}

<PickField
  id="mesh-search"
  label="Radio"
  options={names}
  bind:value={filters.search}
  maxlength={120}
/>
{#each choices as [key, label, all, options] (key)}{@render choice(
    key,
    label,
    all,
    options,
  )}{/each}
{@render choice(
  "evidence",
  "How the link is known",
  "Any way",
  data.options.evidence_types.map((id) => [id, evidenceLabel(id)]),
)}
{@render choice("watched", "Watched", "All radios", [
  ["true", "Only watched radios"],
  ["false", "Only other radios"],
])}
{@render moment("since", "From")}
{@render moment("until", "Until")}
