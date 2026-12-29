<script lang="ts">
  import { operationLabel } from "../../shared/command-labels";
  import type { RuleAction } from "../../shared/rules-api";
  import {
    byteLength,
    characterCount,
    limitField,
  } from "../../shared/text-limit";
  import Button from "../../ui/Button.svelte";
  import NodeSet from "./NodeSet.svelte";
  import RuleField from "./RuleField.svelte";
  import SelectField from "./SelectField.svelte";
  import { actionBlock, concernsNode, defaultAction } from "./draft";
  import { removeEntry } from "./focus";
  import { ruleForm } from "./form";
  import { actionLabels, severityLabels, targetLabels } from "./labels";

  let {
    actions = $bindable(),
    trigger,
  }: { actions: RuleAction[]; trigger: string } = $props();
  const form = ruleForm();
  const problem = $derived(form.problem("actions"));
  const requests = $derived(
    Object.fromEntries(
      form.catalog.operations.map((value) => [value, operationLabel(value)]),
    ),
  );
</script>

{#snippet text(
  label: string,
  path: string,
  value: string,
  oninput: (value: string) => void,
  limit: number,
  measure: (text: string) => number,
  hint = "",
)}
  <RuleField {label} {path} {hint} count={{ text: value, limit, measure }}>
    {#snippet children(attributes)}
      <input
        {...attributes}
        autocomplete="off"
        {value}
        oninput={(event) =>
          oninput(limitField(event.currentTarget, value, limit, measure))}
      />
    {/snippet}
  </RuleField>
{/snippet}

<ol class="rule-items">
  {#each actions as action, index (index)}
    {const path = $derived(`actions.${index}`)}
    <li class="rule-item" aria-label={`action ${index + 1}`}>
      <div class="rule-fields">
        <SelectField
          label="Do this"
          path={`${path}.kind`}
          value={action.kind ?? "notify"}
          options={Object.keys(actionLabels)}
          labels={actionLabels}
          block={(kind) => actionBlock(kind, trigger)}
          onchange={(kind) => {
            actions[index] = defaultAction(kind, trigger);
          }}
        />
        {#if action.kind === "tapback"}
          <RuleField label="Emoji" path={`${path}.emoji`}>
            {#snippet children(attributes)}
              <input
                {...attributes}
                autocomplete="off"
                maxlength="8"
                bind:value={action.emoji}
              />
            {/snippet}
          </RuleField>
        {:else if action.kind === "reply"}
          {@render text(
            "Reply",
            `${path}.text`,
            action.text,
            (value) => {
              action.text = value;
            },
            form.catalog.limits.reply_bytes,
            byteLength,
            "Everyone on the channel can read it.",
          )}
        {:else if action.kind === "notify"}
          {@render text(
            "Text of the notice",
            `${path}.title`,
            action.title,
            (value) => {
              action.title = value;
            },
            form.catalog.limits.title_characters,
            characterCount,
          )}
          <SelectField
            label="Importance"
            value={action.severity ?? "info"}
            options={["info", "warning", "critical"]}
            labels={severityLabels}
            onchange={(severity) => {
              action.severity = severity;
            }}
          />
        {:else if action.kind === "watch"}
          <SelectField
            label="New state"
            value={action.watched ? "watched" : "unwatched"}
            options={["watched", "unwatched"]}
            labels={{ unwatched: "Not watched" }}
            onchange={(value) => {
              action.watched = value === "watched";
            }}
          />
        {:else if action.kind === "request"}
          <SelectField
            label="Ask for"
            path={`${path}.operation`}
            value={action.operation}
            options={form.catalog.operations as (typeof action.operation)[]}
            labels={requests}
            onchange={(operation) => {
              action.operation = operation;
            }}
          />
          <SelectField
            label="Which radio"
            path={`${path}.target.select`}
            value={action.target.select}
            options={["trigger_node", "watched", "heard", "nodes"]}
            labels={targetLabels}
            block={(select) =>
              select === "trigger_node" && !concernsNode(trigger)
                ? "needs a radio"
                : ""}
            onchange={(select) => {
              action.target.select = select;
              if (select !== "nodes") action.target.node_ids = [];
            }}
          />
        {/if}
      </div>
      {#if action.kind === "request" && action.target.select === "nodes"}
        <NodeSet
          label="Selected radios"
          path={`${path}.target.node_ids`}
          bind:values={
            () => action.target.node_ids ?? [],
            (values) => {
              action.target.node_ids = values;
            }
          }
        />
      {/if}
      {#if actions.length > 1}<div class="rule-item-actions">
          <Button
            variant="quiet"
            disabled={form.disabled}
            aria-label={`Remove action ${index + 1}`}
            data-remove
            onclick={(event) =>
              void removeEntry(event, () => actions.splice(index, 1))}
          >
            Remove
          </Button>
        </div>{/if}
    </li>
  {/each}
</ol>
{#if problem}<p class="field-error">{problem}</p>{/if}
{#if actions.length < form.catalog.limits.actions}
  <div class="rule-add">
    <Button
      disabled={form.disabled}
      variant="quiet"
      data-add
      onclick={() => {
        actions.push(defaultAction("notify", trigger));
      }}
    >
      Add action
    </Button>
  </div>
{/if}
