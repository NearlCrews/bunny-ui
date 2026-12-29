<script lang="ts">
  import {
    operationLabel,
    operations,
    stateLabel,
  } from "../../shared/command-labels";
  import { timeZones } from "../../shared/format";
  import { telemetryNameLabel } from "../../shared/telemetry-format";
  import { liveUnits } from "../../shared/unit-choice";
  import type { RuleTrigger } from "../../shared/rules-api";
  import Suggest from "../../ui/Suggest.svelte";
  import ChoiceSet from "./ChoiceSet.svelte";
  import DurationField from "./DurationField.svelte";
  import NumberField from "./NumberField.svelte";
  import RuleField from "./RuleField.svelte";
  import SelectField from "./SelectField.svelte";
  import { defaultTrigger, shownUnit } from "./draft";
  import { channelChoices } from "./channels";
  import { ruleForm } from "./form";
  import { triggerLabels } from "./labels";

  let { trigger = $bindable() }: { trigger: RuleTrigger } = $props();
  const form = ruleForm();
  const events = {
    ...triggerLabels,
    returned: "A radio is heard again",
    recovered: "A connection recovers",
  };
  const event = $derived(
    trigger.kind === "freshness" && trigger.change === "returned"
      ? "returned"
      : trigger.kind === "source_health" && trigger.change === "recovered"
        ? "recovered"
        : (trigger.kind ?? "message"),
  );
  const days = [
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
    "Sunday",
  ].map((label, value) => ({ value, label }));
  /** The channels that the radios have. A chosen one stays, so that it can be cleared. */
  const channels = $derived(
    channelChoices(
      form.channels,
      trigger.kind === "message" ? (trigger.channels ?? []) : [],
    ),
  );
  const outcomes = $derived(
    form.catalog.outcomes.map((value) => ({
      value,
      label: stateLabel(value),
    })),
  );
  const requests = operations.map(({ value }) => ({
    value: value as string,
    label: operationLabel(value),
  }));
  const metrics = $derived(form.catalog.metrics.map((item) => item.name));
  const metricLabels = $derived(
    Object.fromEntries(metrics.map((name) => [name, telemetryNameLabel(name)])),
  );
  const unit = $derived(
    shownUnit(
      form.catalog.metrics.find(
        (item) => trigger.kind === "threshold" && item.name === trigger.metric,
      )?.unit ?? "",
      liveUnits(),
    ),
  );
</script>

<SelectField
  label="Event"
  path="trigger.kind"
  value={event}
  options={Object.keys(events)}
  labels={events}
  onchange={(kind) => {
    if (kind === "returned" || kind === "freshness")
      trigger = {
        kind: "freshness",
        change: kind === "returned" ? "returned" : "silent",
        after_seconds:
          trigger.kind === "freshness" ? trigger.after_seconds : 86400,
      };
    else if (kind === "recovered" || kind === "source_health")
      trigger = {
        kind: "source_health",
        change: kind === "recovered" ? "recovered" : "stopped",
        for_seconds:
          trigger.kind === "source_health" ? trigger.for_seconds : 600,
      };
    else trigger = defaultTrigger(kind);
  }}
/>
{#if trigger.kind === "message"}
  <ChoiceSet
    legend="Channels"
    path="trigger.channels"
    hint="Only channel messages that your connected radios receive. Direct messages, and messages from an MQTT server, never start a rule."
    options={channels}
    bind:values={trigger.channels}
  />
{:else if trigger.kind === "interval"}
  <DurationField
    label="Every"
    path="trigger.every_seconds"
    hint="A time that passes while BunnyUI is not running is skipped."
    bind:value={trigger.every_seconds}
  />
{:else if trigger.kind === "clock"}
  <div class="rule-fields">
    <RuleField label="Time" path="trigger.at">
      {#snippet children(attributes)}
        {#if trigger.kind === "clock"}<input
            {...attributes}
            type="time"
            bind:value={trigger.at}
          />{/if}
      {/snippet}
    </RuleField>
    <RuleField label="Time zone" path="trigger.timezone">
      {#snippet children(attributes)}
        {#if trigger.kind === "clock"}<Suggest
            {...attributes}
            options={timeZones().map((zone) => [zone, zone])}
            maxlength={64}
            bind:value={trigger.timezone}
          />{/if}
      {/snippet}
    </RuleField>
  </div>
  <ChoiceSet
    legend="Days"
    path="trigger.days"
    options={days}
    bind:values={trigger.days}
  />
{:else if trigger.kind === "freshness"}
  <div class="rule-fields">
    <DurationField
      label="Not heard for"
      path="trigger.after_seconds"
      bind:value={trigger.after_seconds}
    />
  </div>
{:else if trigger.kind === "threshold"}
  <div class="rule-fields">
    <SelectField
      label="Measurement"
      path="trigger.metric"
      value={trigger.metric}
      options={metrics}
      labels={metricLabels}
      onchange={(metric) => {
        if (trigger.kind === "threshold") trigger.metric = metric;
      }}
    />
    <SelectField
      label="Direction"
      value={trigger.direction}
      options={["below", "above"]}
      labels={{ below: "Falls below", above: "Rises above" }}
      onchange={(direction) => {
        if (trigger.kind === "threshold") trigger.direction = direction;
      }}
    />
    <NumberField
      label={`Limit (${unit.symbol})`}
      path="trigger.value"
      toShown={unit.toShown}
      toStored={unit.toStored}
      bind:value={trigger.value}
    />
    <NumberField
      label={`Reset at (${unit.symbol})`}
      path="trigger.clear_value"
      hint="The rule can start again after the measurement passes this value."
      toShown={unit.toShown}
      toStored={unit.toStored}
      bind:value={trigger.clear_value}
    />
  </div>
{:else if trigger.kind === "source_health"}
  <div class="rule-fields">
    <DurationField
      label="After not collecting for"
      path="trigger.for_seconds"
      bind:value={trigger.for_seconds}
    />
  </div>
{:else if trigger.kind === "command_outcome"}
  <ChoiceSet
    legend="Results"
    path="trigger.outcomes"
    options={outcomes}
    bind:values={trigger.outcomes}
  />
  <ChoiceSet
    legend="Requests"
    path="trigger.operations"
    hint="Select none to include every request. Requests that a rule sent never start another rule."
    options={requests}
    bind:values={trigger.operations}
  />
{/if}
