<script lang="ts">
  import type { RuleSummary } from "../../shared/rules-api";
  import RuleSwitch from "./RuleSwitch.svelte";
  import { ruleSentence } from "./labels";

  let {
    rules,
    networkName,
    edited,
    pending,
    onswitch,
    onnavigate,
  }: {
    rules: readonly RuleSummary[];
    /** Empty while every rule is on the same network. */
    networkName: (id: string) => string;
    /** Whether a rule has edits that are not saved. */
    edited: (id: string) => boolean;
    /** The rule that a change is running for. */
    pending: string;
    onswitch: (rule: RuleSummary, on: boolean) => void;
    onnavigate: (event: MouseEvent, path: string) => void;
  } = $props();
</script>

<ul class="link-rows" aria-label="Your rules">
  {#each rules as rule (rule.id)}
    {const network = $derived(networkName(rule.network_id))}
    <li class="ui-switch rule-row">
      <a
        class="link-row"
        href={`/rules/${rule.id}`}
        onclick={(event) => onnavigate(event, `/rules/${rule.id}`)}
      >
        <strong><bdi>{rule.name || "Rule without a name"}</bdi></strong>
        <span class="metadata">
          {ruleSentence(rule, new Date(), edited(rule.id))}
          {#if network}On <bdi>{network}</bdi>.{/if}
        </span>
      </a>
      <RuleSwitch
        {rule}
        name={`Run ${rule.name || "the rule without a name"}`}
        {pending}
        {onswitch}
      />
    </li>
  {/each}
</ul>
