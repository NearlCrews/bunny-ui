<script lang="ts">
  import { telemetryNameLabel } from "../../shared/telemetry-format";
  import { liveUnits } from "../../shared/unit-choice";
  import type { Comparison } from "../../shared/rules-api";
  import DurationField from "./DurationField.svelte";
  import NodeSet from "./NodeSet.svelte";
  import NumberField from "./NumberField.svelte";
  import RuleField from "./RuleField.svelte";
  import SelectField from "./SelectField.svelte";
  import { defaultCondition, fieldBlock, shownUnit } from "./draft";
  import { ruleForm } from "./form";
  import { fieldLabels, operatorLabels } from "./labels";

  let {
    item = $bindable(),
    path,
    trigger,
  }: { item: Comparison; path: string; trigger: string } = $props();
  const form = ruleForm();
  const operators = $derived(
    form.catalog.fields.find((option) => option.field === item.field)
      ?.operators ?? [item.operator],
  );
  const metrics = $derived(form.catalog.metrics.map((metric) => metric.name));
  const metricLabels = $derived(
    Object.fromEntries(metrics.map((name) => [name, telemetryNameLabel(name)])),
  );
  const unit = $derived(
    shownUnit(
      form.catalog.metrics.find((metric) => metric.name === item.metric)
        ?.unit ?? "",
      liveUnits(),
    ),
  );
</script>

{#snippet textField(
  label: string,
  key: "text" | "start" | "end" | "timezone",
  type: "text" | "time",
  hint = "",
)}
  <RuleField {label} path={`${path}.${key}`} {hint}>
    {#snippet children(attributes)}
      <input
        {...attributes}
        {type}
        autocomplete="off"
        spellcheck="false"
        maxlength={type === "text"
          ? form.catalog.limits.pattern_characters
          : undefined}
        value={item[key] ?? ""}
        oninput={(event) => {
          item[key] = event.currentTarget.value;
        }}
      />
    {/snippet}
  </RuleField>
{/snippet}

<div class="rule-fields">
  <SelectField
    label="What to check"
    path={`${path}.field`}
    value={item.field}
    options={form.catalog.fields.map((option) => option.field)}
    labels={fieldLabels}
    block={(field) => fieldBlock(field, trigger, form.catalog)}
    onchange={(field) => {
      item = defaultCondition(field);
    }}
  />
  {#if operators.length > 1}
    <SelectField
      label="Comparison"
      path={`${path}.operator`}
      value={item.operator}
      options={operators}
      labels={operatorLabels}
      onchange={(operator) => {
        item.operator = operator;
      }}
    />
  {/if}
  {#if item.field === "message_text"}
    {@render textField(
      "Matches pattern",
      "text",
      "text",
      "A regular expression. For example, (?i)^ping finds messages that start with ping, in small or capital letters.",
    )}
  {:else if operators[0] === "is"}
    <SelectField
      label="Value"
      path={`${path}.flag`}
      value={item.flag === false ? "no" : "yes"}
      options={["yes", "no"]}
      onchange={(value) => {
        item.flag = value === "yes";
      }}
    />
  {:else if item.field === "local_time"}
    {@render textField("From", "start", "time")}
    {@render textField("Until", "end", "time")}
    {@render textField("Time zone", "timezone", "text")}
  {:else if item.field === "last_heard_seconds"}
    <DurationField
      label="Time"
      path={`${path}.number`}
      bind:value={item.number}
    />
  {:else if item.field === "metric"}
    <SelectField
      label="Measurement"
      path={`${path}.metric`}
      value={item.metric ?? ""}
      options={metrics}
      labels={metricLabels}
      onchange={(metric) => {
        item.metric = metric;
      }}
    />
    <NumberField
      label={`Value (${unit.symbol})`}
      path={`${path}.number`}
      toShown={unit.toShown}
      toStored={unit.toStored}
      bind:value={item.number}
    />
    <DurationField
      label="Measured within"
      path={`${path}.max_age_seconds`}
      bind:value={item.max_age_seconds}
    />
  {:else if item.field !== "node"}
    <NumberField
      label="Value"
      path={`${path}.number`}
      bind:value={item.number}
    />
  {/if}
</div>
{#if item.field === "node"}
  <NodeSet
    label="Radios"
    path={`${path}.node_ids`}
    bind:values={
      () => item.node_ids ?? [],
      (values) => {
        item.node_ids = values;
      }
    }
  />
{/if}
