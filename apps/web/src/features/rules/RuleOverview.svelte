<script lang="ts">
  import { isUnauthorized } from "../../shared/api";
  import { pageHeading } from "../../shared/focus";
  import { dateTime } from "../../shared/format";
  import {
    rulesApi,
    type AutomationSettings,
    type RuleDetail,
    type RuleSummary,
    type RunPage,
  } from "../../shared/rules-api";
  import { turnOnSending } from "../../shared/sending";
  import Button from "../../ui/Button.svelte";
  import ConfirmDialog from "../../ui/ConfirmDialog.svelte";
  import FactRows from "../../ui/FactRows.svelte";
  import LinkButton from "../../ui/LinkButton.svelte";
  import LinkRow from "../../ui/LinkRow.svelte";
  import Notice from "../../ui/Notice.svelte";
  import SendingPaused from "../../ui/SendingPaused.svelte";
  import RuleSwitch from "./RuleSwitch.svelte";
  import { isSchedule } from "./draft";
  import { description, lastRun, problem, totals, usage } from "./overview";

  let {
    detail,
    edited,
    settings,
    canSend,
    pending,
    status,
    error,
    onswitch,
    onnavigate,
    onremove,
    onexpired,
    onreload,
  }: {
    detail: RuleDetail;
    edited: boolean;
    settings: AutomationSettings;
    canSend: boolean;
    pending: string;
    status: string;
    error: string;
    onswitch: (rule: RuleSummary, on: boolean) => void;
    onnavigate: (event: MouseEvent, href: string) => void;
    onremove: (rule: RuleSummary) => Promise<void>;
    onexpired: () => void;
    onreload: () => void;
  } = $props();
  const rule = $derived(detail.summary);
  const on = $derived(rule.status === "enabled");
  const shown = $derived(on && detail.active ? detail.active : detail.draft);
  const issue = $derived(problem(detail.check));
  const base = $derived(`/rules/${rule.id}`);
  let deleting = $state.raw<RuleSummary | null>(null);
  let page = $state.raw<RunPage | null>(null);
  let failed = $state(false);
  const latest = $derived(rule.last_run?.id);
  $effect(() => {
    if (!latest) return;
    const controller = new AbortController();
    rulesApi
      .runs(rule.id, undefined, controller.signal, "all", 1)
      .then((value) => {
        if (!controller.signal.aborted) {
          page = value;
          failed = false;
        }
      })
      .catch((failure: unknown) => {
        if (controller.signal.aborted) return;
        if (isUnauthorized(failure)) onexpired();
        else failed = true;
      });
    return () => controller.abort();
  });
</script>

<p>{description(shown)}</p>
{#if settings.clock_paused_at}
  <Notice title="Rules wait for the clock">Check the time in Rules.</Notice>
{/if}
{#if rule.transmits && settings.transmissions_paused}
  <SendingPaused
    canTurnOn={canSend}
    onchanged={onreload}
    onturnon={() => turnOnSending(onexpired)}
  />
{/if}
{#if settings.automation_paused}
  <Notice title="Every rule is paused">Resume automation in Rules.</Notice>
{/if}
{#if on || !issue}
  <label class="ui-switch rule-toggle">
    <span>
      <strong>Run this rule</strong><span class="metadata">
        {on ? "On" : "Off"}
      </span>
    </span>
    <RuleSwitch {rule} name="Run this rule" {pending} {onswitch} />
  </label>
{/if}
{#if on ? rule.draft_changed : issue}
  <Notice title={on ? "Saved changes not running" : "Finish before turning on"}>
    {#if on}<p>The earlier version still runs.</p>{/if}
    {#if issue || edited}
      {#if issue}<p>{issue}</p>{/if}
      <LinkButton variant="primary" href={base + "/edit"} {onnavigate}>
        Edit rule
      </LinkButton>
    {:else}
      <Button
        variant="primary"
        pending={!!pending}
        onclick={() => onswitch(rule, true)}
      >
        Run saved changes
      </Button>
    {/if}
  </Notice>
{/if}
<p class="action-status" role="status" tabindex="-1">{status}</p>
<p class="field-error" role="alert">{deleting ? "" : error}</p>
<FactRows
  facts={[
    {
      name: "Last run",
      value: lastRun(rule, new Date().toISOString()),
      title: rule.last_run ? dateTime(rule.last_run.started_at) : undefined,
    },
    { name: "Limit used", value: usage(shown.policy, rule.runs_in_window) },
  ]}
/>
<ul class="link-rows" aria-label="Rule tools">
  <LinkRow
    title="Activity"
    href={base + "/activity"}
    {onnavigate}
    detail={!latest
      ? "No runs yet"
      : failed
        ? "Open activity to try again"
        : page
          ? totals(page, rule.transmits) + " in 24 hours"
          : "Loading activity…"}
  />
  <LinkRow
    title="Edit rule"
    href={base + "/edit"}
    {onnavigate}
    detail={edited
      ? "Has unsaved changes"
      : !detail.draft.scope.network_id
        ? "Needs a mesh group"
        : "Trigger, conditions, and limits"}
  />
  <LinkRow
    title="Preview"
    href={base + "/preview"}
    {onnavigate}
    detail={detail.check.issues.length && !edited
      ? "Finish editing first"
      : isSchedule(detail.draft.trigger.kind)
        ? "See the next 5 scheduled times"
        : "Test without sending"}
  />
</ul>
<div class="rule-delete">
  <Button
    variant="danger"
    disabled={!!pending}
    onclick={() => (deleting = rule)}
  >
    Delete rule
  </Button>
</div>

<ConfirmDialog
  open={!!deleting}
  title={`Delete ${deleting?.name || "this rule"}?`}
  description={(deleting?.status === "enabled"
    ? "This turns off the rule, cancels any waiting requests, and deletes"
    : "This deletes") +
    " the rule, its versions, and its activity. Requests that were already sent stay in the request list."}
  action="Delete rule"
  pending={!!pending}
  {error}
  focusFallback={pageHeading}
  onconfirm={() => {
    if (deleting) void onremove(deleting);
  }}
  oncancel={() => (deleting = null)}
/>
