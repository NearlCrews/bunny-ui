<script lang="ts">
  import type { RuleDefinition } from "../../shared/rules-api";
  import NumberField from "./NumberField.svelte";
  import { ruleForm } from "./form";

  let {
    policy = $bindable(),
  }: { policy: NonNullable<RuleDefinition["policy"]> } = $props();
  const form = ruleForm();
  const id = $props.id();
  const windowPath = "policy.max_runs_window_seconds";
  const unlimited = $derived(policy.max_runs === 0);
  const windowError = $derived(form.problem(windowPath));
</script>

<NumberField
  label="Run at most"
  path="policy.max_runs"
  bind:value={policy.max_runs}
  hideNumber={unlimited}
  min={1}
  max={form.catalog.limits.max_runs}
  step={1}
>
  {#snippet unitChoice(disabled, labelId)}
    <select
      id={labelId}
      aria-label={labelId ? undefined : "Run at most: window"}
      aria-invalid={windowError ? "true" : undefined}
      aria-describedby={windowError ? `${id}-window-error` : undefined}
      {disabled}
      value={unlimited && !windowError ? 0 : policy.max_runs_window_seconds}
      onchange={({ currentTarget }) => {
        const seconds = Number(currentTarget.value);
        if (seconds === 0) {
          policy.max_runs = 0;
          policy.max_runs_window_seconds = 86_400;
        } else {
          if (unlimited) policy.max_runs = 6;
          policy.max_runs_window_seconds = seconds;
        }
      }}
    >
      <option value={3600}>
        {policy.max_runs === 1 ? "time" : "times"} in an hour
      </option>
      <option value={86400}>
        {policy.max_runs === 1 ? "time" : "times"} in a day
      </option>
      <option value={0}>No limit</option>
    </select>
  {/snippet}
</NumberField>
{#if windowError}<p class="field-error" id={`${id}-window-error`}>
    {windowError}
  </p>{/if}
