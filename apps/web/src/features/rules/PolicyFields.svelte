<script lang="ts">
  import type { Snippet } from "svelte";
  import type { RuleDefinition } from "../../shared/rules-api";
  import DurationField from "./DurationField.svelte";
  import NumberField from "./NumberField.svelte";
  import SelectField from "./SelectField.svelte";
  import { concernsNode, isSchedule } from "./draft";
  import { ruleForm } from "./form";

  let {
    policy = $bindable(),
    trigger,
    actions,
    radioCount,
    children,
  }: {
    policy: NonNullable<RuleDefinition["policy"]>;
    trigger: string;
    actions: RuleDefinition["actions"];
    radioCount: number;
    children: Snippet;
  } = $props();
  const asks = $derived(actions.some(({ kind }) => kind === "request"));
  const answers = $derived(
    actions.some(({ kind }) => kind === "tapback" || kind === "reply"),
  );
  const form = ruleForm();
  const uid = $props.id();
  const multiple = $derived(
    actions.some(
      (action) =>
        action.kind === "request" && action.target.select !== "trigger_node",
    ),
  );
  const mqtt = $derived(
    (asks || answers) && !isSchedule(trigger) && trigger !== "source_health",
  );
</script>

<div class="rule-fields">
  <DurationField
    label="Wait before running again"
    path="policy.cooldown_seconds"
    hint="What happens in this time is skipped, not saved for later."
    bind:value={policy.cooldown_seconds}
  />
  {#if concernsNode(trigger) || policy.cooldown_scope === "node" || form.problem("policy.cooldown_scope")}
    <SelectField
      label="Wait applies to"
      path="policy.cooldown_scope"
      value={policy.cooldown_scope ?? "rule"}
      options={["rule", "node"]}
      labels={{ rule: "The whole rule", node: "Each radio separately" }}
      block={(scope) =>
        scope === "node" && !concernsNode(trigger) ? "needs a radio" : ""}
      onchange={(scope) => {
        policy.cooldown_scope = scope;
      }}
    />
  {/if}
  {@render children()}
  <!-- A limit that does nothing here only raises questions. One that blocks the rule stays. -->
  {#if (answers && radioCount > 1) || policy.max_responders !== 1 || form.problem("policy.max_responders")}<NumberField
      label="Most of your radios that answer"
      path="policy.max_responders"
      hint="With one, only one of your radios answers a message that several heard."
      min={1}
      max={4}
      step={1}
      bind:value={policy.max_responders}
    />{/if}
  {#if multiple || policy.max_targets !== 1 || form.problem("policy.max_targets")}<NumberField
      label="Most radios to ask each time"
      path="policy.max_targets"
      min={1}
      max={10}
      step={1}
      bind:value={policy.max_targets}
    />{/if}
  {#if asks || policy.max_attempts !== 1 || form.problem("policy.max_attempts")}<NumberField
      label="Attempts for each request"
      path="policy.max_attempts"
      hint="A request is tried again only when no reply comes."
      min={1}
      max={3}
      step={1}
      bind:value={policy.max_attempts}
    />{/if}
  {#if (policy.max_attempts ?? 1) > 1 || policy.retry_delay_seconds !== 900 || form.problem("policy.retry_delay_seconds")}<DurationField
      label="Wait between attempts"
      path="policy.retry_delay_seconds"
      hint="At least 3 hours for a traceroute, 4 for neighbor info, and 1 for the rest."
      bind:value={policy.retry_delay_seconds}
    />{/if}
</div>
{#if mqtt || policy.allow_mqtt_input || form.problem("policy.allow_mqtt_input")}
  <div class="ui-field">
    <label class="rule-check">
      <input
        type="checkbox"
        disabled={form.disabled}
        aria-describedby={`${uid}-mqtt`}
        bind:checked={policy.allow_mqtt_input}
      />
      <span>Also send for MQTT events</span>
    </label>
    <p class="field-hint" id={`${uid}-mqtt`}>
      Without this, an event that came only over MQTT can show a notice, but
      sends nothing.
    </p>
  </div>
{/if}
