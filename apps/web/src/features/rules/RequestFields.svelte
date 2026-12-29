<script lang="ts">
  import type { RuleAction, RuleCatalog } from "../../shared/rules-api";
  import DurationField from "./DurationField.svelte";
  import SelectField from "./SelectField.svelte";
  import { channelChoices } from "./channels";
  import { ruleForm } from "./form";

  let {
    action = $bindable(),
    path,
    radios,
  }: {
    action: Extract<RuleAction, { kind?: "request" }>;
    path: string;
    radios: NonNullable<RuleCatalog["radios"]>;
  } = $props();
  const form = ruleForm();
  const hop = $derived(
    radios.every((radio) => radio.hop_limit === radios[0]?.hop_limit)
      ? radios[0]?.hop_limit
      : null,
  );
  const hops = Array.from({ length: 8 }, (_, i) => String(i));
  const choices = $derived(
    channelChoices(form.channels, [action.channel_index ?? 0]),
  );
</script>

<!-- How a request is sent. The defaults fit almost every rule. -->
{#if action.target.select !== "trigger_node" || action.target.heard_within_seconds !== 86400 || form.problem(path + ".target.heard_within_seconds")}
  <DurationField
    label="Ask only radios heard within"
    path={`${path}.target.heard_within_seconds`}
    bind:value={action.target.heard_within_seconds}
  />
{/if}
{#if Object.keys(form.channels).some((index) => index !== "0") || action.channel_index !== 0 || form.problem(path + ".channel_index")}
  <SelectField
    label="Channel"
    path={`${path}.channel_index`}
    value={`${action.channel_index ?? 0}`}
    options={choices.map(({ value }) => `${value}`)}
    labels={Object.fromEntries(
      choices.map(({ value, label }) => [value, label]),
    )}
    onchange={(value) => (action.channel_index = Number(value))}
  />
{/if}
<SelectField
  label="Hop limit"
  path={path + ".hop_limit"}
  value={String(action.hop_limit ?? "")}
  options={hops}
  labels={Object.fromEntries(
    hops.map((value) => [
      value,
      value === "0"
        ? "0 hops (direct only)"
        : value === "1"
          ? "1 hop"
          : value + " hops",
    ]),
  )}
  placeholder={"Use radio setting" + (hop == null ? "" : ` (${hop})`)}
  hint="Higher than your radio setting sends nothing."
  onchange={(value) => (action.hop_limit = value === "" ? null : Number(value))}
/>
