<script lang="ts">
  import { timeZoneName } from "../../shared/format";
  import { fromLocalInput } from "../../shared/time-input";
  import Field from "../../ui/Field.svelte";
  import type { SummaryGrain } from "./contracts";

  let {
    id,
    grain,
    from = $bindable(),
    to = $bindable(),
    fromError,
    toError,
  }: {
    id: string;
    grain: SummaryGrain;
    from: string;
    to: string;
    fromError: string;
    toError: string;
  } = $props();

  const daily = $derived(grain === "daily");
  const zone = (value: string): string =>
    timeZoneName(fromLocalInput(value) ?? new Date().toISOString());
  const type = $derived(daily ? "date" : "datetime-local");
</script>

<Field
  id={`${id}-from`}
  label={daily ? "First day (UTC)" : `From (${zone(from)})`}
  {type}
  bind:value={from}
  error={fromError}
  required
/>
<Field
  id={`${id}-to`}
  label={daily ? "Last day (UTC)" : `Until (${zone(to)})`}
  {type}
  bind:value={to}
  error={toError}
  required
/>
