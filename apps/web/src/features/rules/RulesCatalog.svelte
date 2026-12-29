<script lang="ts">
  import type { RuleAttempt } from "../../shared/rules-api";
  import PlanActions from "./PlanActions.svelte";
  import { label, outcomeLabels, previewLabels, reasonLabels } from "./labels";

  const uid = $props.id();
  const attempt: RuleAttempt = {
    id: "reference",
    position: 0,
    number: 1,
    kind: "request",
    decision: "send",
    reason: null,
    operation: "traceroute",
    airtime_ms: 1900,
    at: "2026-12-24T12:30:00Z",
    channel_index: 0,
    command_id: null,
    next_at: null,
    outcome: null,
    outcome_reason: null,
    retry_at: null,
    source_id: "fictional-radio",
    source_name: "Fictional radio",
    target_id: "fictional-ridge",
    target_name: "Fictional Ridge",
    target_native_id: null,
  };
  const sent = { ...attempt, command_id: "fictional-command" };
  const stories: Array<{
    name: string;
    outcome: string;
    reason?: string;
    planned?: boolean;
    action?: RuleAttempt;
  }> = [
    { name: "Dry run", outcome: "acted", planned: true, action: attempt },
    {
      name: "Reply received",
      outcome: "acted",
      action: { ...sent, outcome: "completed" },
    },
    {
      name: "Channel message",
      outcome: "acted",
      action: {
        ...sent,
        kind: "tapback",
        operation: "channel_tapback",
        target_name: null,
        outcome: "no_response",
      },
    },
    {
      name: "Limit reached",
      outcome: "skipped",
      action: {
        ...attempt,
        decision: "skip",
        reason: "source_airtime_budget",
        airtime_ms: 0,
        next_at: "2026-12-24T12:50:00Z",
      },
    },
    { name: "Missed time", outcome: "skipped", reason: "skipped_offline" },
  ];
  let selected = $state(0);
  const story = $derived(stories[selected]);
</script>

<p class="lede">
  Fictional results in the production component. No rule runs and no radio is
  contacted.
</p>
<div class="ui-field">
  <label for={uid}>Rule outcome</label>
  <select id={uid} bind:value={selected}>
    {#each stories as option, index (option.name)}
      <option value={index}>{option.name}</option>
    {/each}
  </select>
</div>
{#if story}
  <div class="rule-steps">
    <p>
      <span class="status-label">
        {label(story.planned ? previewLabels : outcomeLabels, story.outcome)}
      </span>
    </p>
    {#if story.reason}<p>{label(reasonLabels, story.reason)}</p>{/if}
    {#if story.action}<PlanActions
        actions={[story.action]}
        planned={story.planned}
      />{/if}
  </div>
{/if}
