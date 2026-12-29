<script lang="ts">
  import NumberField from "./NumberField.svelte";
  import { durationUnit, durationUnits } from "./draft";
  let {
    label,
    path,
    hint = "",
    value = $bindable(),
  }: {
    label: string;
    path: string;
    hint?: string;
    /** Whole seconds. */
    value: number | null | undefined;
  } = $props();
  let chosen = $state<number | null>(null);
  const unit = $derived(chosen ?? durationUnit(value ?? 0));
</script>

<NumberField
  {label}
  {path}
  {hint}
  bind:value
  min={0}
  toShown={(stored) => Number((stored / unit).toFixed(4))}
  toStored={(shown) => Math.round(shown * unit)}
  onedit={() => (chosen = unit)}
>
  {#snippet unitChoice(disabled)}
    <select
      aria-label={`${label}: unit`}
      {disabled}
      value={unit}
      onchange={(event) => {
        const next = Number(event.currentTarget.value);
        if (typeof value === "number")
          value = Math.round((value / unit) * next);
        chosen = next;
      }}
    >
      {#each durationUnits as option (option.seconds)}<option
          value={option.seconds}
        >
          {value === unit ? option.label.slice(0, -1) : option.label}
        </option>{/each}
    </select>
  {/snippet}
</NumberField>
