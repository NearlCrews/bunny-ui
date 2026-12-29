<script lang="ts">
  import { channelPhrase } from "../../shared/channel-names";
  import { operationLabel, outcomeLabel } from "../../shared/command-labels";
  import { dateTime } from "../../shared/format";
  import type { PlannedAction, RuleAttempt } from "../../shared/rules-api";
  import { airtime } from "./draft";
  import { type RuleForm, ruleForm } from "./form";
  import { actionLabels, label, reasonLabels } from "./labels";

  let {
    actions,
    planned = false,
  }: {
    actions: ReadonlyArray<PlannedAction | RuleAttempt>;
    /** These actions belong to a preview, so none of them happened. */
    planned?: boolean;
  } = $props();

  // The catalog of the interface shows these actions without a rule.
  const form = ruleForm() as RuleForm | undefined;
  const decisions = $derived({
    send: planned ? "Would send" : "Queued",
    apply: planned ? "Would apply" : "Applied",
    skip: planned ? "Would skip" : "Skipped",
  } as Record<string, string>);
</script>

<ul class="rule-attempts">
  {#each actions as action, index (index)}
    <li>
      <strong>
        {decisions[action.decision] ?? action.decision}: {action.operation
          ? operationLabel(action.operation)
          : label(actionLabels, action.kind)}
      </strong>
      {#if action.reason}<p>{label(reasonLabels, action.reason)}</p>{/if}
      {#if "number" in action && action.number > 1}<p>
          Attempt {action.number}
        </p>{/if}
      {#if action.target_name || action.target_native_id}
        <p>
          To <bdi>{action.target_name ?? action.target_native_id}</bdi>
          {#if action.channel_index !== null && action.channel_index !== undefined}·
            {channelPhrase(action.channel_index, form?.channels)}{/if}
        </p>
      {/if}
      {#if action.source_name}<p>
          Through <bdi>{action.source_name}</bdi>{action.airtime_ms
            ? ` · about ${airtime(action.airtime_ms)} of airtime`
            : ""}
        </p>{/if}
      {#if action.next_at}<p>
          Can run again {dateTime(action.next_at)}
        </p>{/if}
      {#if "command_id" in action && action.command_id}
        <p>
          Result: {action.outcome
            ? outcomeLabel(action.outcome, action.operation)
            : "Waiting"}
          {#if action.outcome_reason}(<code>
              {action.outcome_reason}
            </code>){/if}
        </p>
        {#if action.retry_at}<p>
            Next attempt {dateTime(action.retry_at)}
          </p>{/if}
        <p class="metadata">Command <code>{action.command_id}</code></p>
      {/if}
    </li>
  {/each}
</ul>
