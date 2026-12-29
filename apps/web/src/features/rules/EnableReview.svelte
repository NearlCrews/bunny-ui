<script lang="ts">
  import type { AutomationSettings, RuleCheck } from "../../shared/rules-api";
  import ConfirmDialog from "../../ui/ConfirmDialog.svelte";
  import FactRows from "../../ui/FactRows.svelte";
  import { estimateText } from "./draft";

  let {
    open,
    name,
    check,
    settings,
    pending,
    error,
    onconfirm,
    oncancel,
  }: {
    open: boolean;
    name: string;
    check: RuleCheck | null;
    settings: AutomationSettings | null;
    pending: boolean;
    error: string;
    onconfirm: () => void;
    oncancel: () => void;
  } = $props();
  const estimate = $derived(estimateText(check));
</script>

<!-- A rule that sends does so without a person, so a person agrees to it once. -->
<ConfirmDialog
  {open}
  title={`Turn on ${name || "this rule"}?`}
  description="BunnyUI will transmit without asking you again. Everyone on the channel can hear these requests."
  action="Turn on"
  variant="primary"
  {pending}
  {error}
  focusFallback={() => document.getElementById("page-heading")}
  {onconfirm}
  {oncancel}
>
  {#if estimate}
    <FactRows
      facts={[
        { name: "Estimated sends", value: estimate.sends },
        { name: "Airtime", value: estimate.airtime },
      ]}
    />
    {#if settings?.automation_paused || settings?.transmissions_paused}
      <p>
        {settings.automation_paused ? "Automation" : "Sending"} is paused now, so
        the rule sends nothing.
      </p>
    {/if}
  {/if}
</ConfirmDialog>
