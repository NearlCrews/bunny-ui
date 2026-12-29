<script lang="ts">
  import type { RuleSummary } from "../../shared/rules-api";
  let {
    rule,
    name,
    pending,
    onswitch,
  }: {
    rule: RuleSummary;
    name: string;
    pending: string;
    onswitch: (rule: RuleSummary, on: boolean) => void;
  } = $props();
</script>

<input
  type="checkbox"
  role="switch"
  aria-label={name}
  checked={rule.status === "enabled"}
  aria-busy={pending === rule.id || undefined}
  disabled={pending !== "" && pending !== rule.id}
  onchange={({ currentTarget }) => {
    const on = currentTarget.checked;
    currentTarget.checked = !on;
    if (!pending) onswitch(rule, on);
  }}
/>
