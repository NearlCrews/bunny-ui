<script lang="ts">
  import { focusLinkTo, keepFocus, pageHeading } from "../../shared/focus";
  import type { RuleRoute } from "../../shared/rule-route";
  import { onDestroy, untrack } from "svelte";
  import {
    ApiError,
    errorMessage,
    isPermissionDenied,
    isRevisionConflict,
    isUnauthorized,
    MutationKey,
  } from "../../shared/api";
  import {
    CoalescedRefresh,
    LIVE_BACKGROUND_DELAY,
  } from "../../shared/pending-refresh";
  import {
    type AutomationSettings,
    type RuleCatalog,
    type RuleChange,
    type RuleCheck,
    type RuleDetail,
    rulesApi,
    type RuleSummary,
    type RuleTemplate,
  } from "../../shared/rules-api";
  import { type Network, sourcesApi } from "../../shared/sources-api";
  import type { Snapshot } from "../../shared/types";
  import AccessDenied from "../../ui/AccessDenied.svelte";
  import Button from "../../ui/Button.svelte";
  import ConfirmDialog from "../../ui/ConfirmDialog.svelte";
  import Notice from "../../ui/Notice.svelte";
  import AutomationPanel from "./AutomationPanel.svelte";
  import EnableReview from "./EnableReview.svelte";
  import NewRule from "./NewRule.svelte";
  import RuleJsonPage from "./RuleJsonPage.svelte";
  import PreviewPanel from "./PreviewPanel.svelte";
  import RuleEditor from "./RuleEditor.svelte";
  import RuleActivity from "./RuleActivity.svelte";
  import { channelNames } from "./channels";
  import RuleOverview from "./RuleOverview.svelte";
  import { problem } from "./overview";
  import RuleList from "./RuleList.svelte";
  import {
    draftFrom,
    preferredNetwork,
    isEdited,
    newBudgetForm,
    NEW_RULE,
    reconcile,
    transmits,
    type RuleDrafts,
    type RuleSuggestion,
  } from "./draft";

  let {
    ruleId,
    path,
    route,
    title,
    ruleName = $bindable(),
    snapshot,
    permissions,
    drafts = $bindable(),
    suggestion = $bindable(null),
    onnavigate,
    onvisit,
    onrecheck,
    onexpired,
  }: {
    /** The rule in the address, `new`, or null for the list alone. */
    ruleId: string | null;
    path: string;
    route: RuleRoute;
    title: string;
    ruleName: string;
    snapshot: Snapshot | null;
    permissions: readonly string[];
    drafts: RuleDrafts;
    /** A template from an answer. It opens as an unsaved new rule. */
    suggestion?: RuleSuggestion | null;
    onnavigate: (event: MouseEvent, path: string) => void;
    onvisit: (path: string, moveFocus?: boolean) => void;
    /** Asks the server for the permissions again. */
    onrecheck: () => void;
    onexpired: () => void;
  } = $props();

  let rules = $state.raw<RuleSummary[] | null>(null);
  let catalog = $state.raw<RuleCatalog | null>(null);
  let networks = $state.raw<Network[]>([]);
  let settings = $state.raw<AutomationSettings | null>(null);
  let detail = $state.raw<RuleDetail | null>(null);
  let conflict = $state(false);
  let missing = $state(false);
  let error = $state("");
  /** Unsaved budgets stay while a rule is open. */
  let budgets = $state(newBudgetForm());
  let status = $state("");
  let announcement = "";
  const canManage = $derived(permissions.includes("rules:manage"));
  const current = $derived(detail?.summary.id === ruleId ? detail : null);
  $effect(() => {
    ruleName = current ? current.summary.name || "Rule without a name" : "";
  });
  const heading = $derived(route === "rule" && ruleName ? ruleName : title);
  let previous = "";
  let announced = false;

  // The next page reads the message when it mounts, so set it before that.
  $effect.pre(() => {
    void path;
    status = announcement;
    announced = announcement !== "";
    announcement = "";
  });
  $effect(() => {
    const before = previous;
    previous = path;
    const returning = before === path + "/json";
    if (announced) return;
    if (
      before.slice(0, before.lastIndexOf("/")) === path &&
      (route === "rule" || route === "rules" || returning)
    ) {
      const advanced =
        returning &&
        document.querySelector<HTMLDetailsElement>(".rule-form details");
      if (advanced) advanced.open = true;
      void focusLinkTo(
        before,
        route === "rule" ? ".rules-page .link-rows" : undefined,
      );
    }
  });
  const sources = $derived(
    (snapshot?.sources ?? []).filter(
      (source) => source.protocol === "meshtastic",
    ),
  );

  function accept(next: RuleDetail): void {
    const { id, revision } = next.summary;
    // A slower background read must not replace what a change just returned.
    if (detail?.summary.id === id && detail.summary.revision > revision) return;
    // The answer to a switch in the list can come while another rule is open.
    const shown = id === ruleId || ruleId === NEW_RULE;
    if (shown) detail = next;
    const merged = reconcile(drafts[id], next.draft, revision);
    if (!drafts[id] && !next.draft.scope.network_id) {
      merged.draft.definition.scope.network_id = preferredNetwork(
        next.draft,
        networks,
        catalog?.radios,
      );
    }
    if (merged.draft !== drafts[id]) drafts[id] = merged.draft;
    if (shown) conflict = merged.conflict;
    if (rules) {
      rules = rules.some((rule) => rule.id === id)
        ? rules.map((rule) => (rule.id === id ? next.summary : rule))
        : [...rules, next.summary];
    }
  }

  const refresh = new CoalescedRefresh<"all">({
    backgroundDelay: LIVE_BACKGROUND_DELAY,
    priorityConflict: "abort",
    execute: async ({ signal }) => {
      const id = ruleId && ruleId !== NEW_RULE ? ruleId : null;
      try {
        const [list, automation, options, names, found] = await Promise.all([
          rulesApi.list(signal),
          rulesApi.settings(signal),
          catalog ?? rulesApi.catalog(signal),
          sourcesApi.networks(signal),
          id
            ? rulesApi.detail(id, signal).catch((failure: unknown) => {
                if (failure instanceof ApiError && failure.status === 404)
                  return null;
                throw failure;
              })
            : null,
        ]);
        if (signal.aborted) return;
        rules = list;
        settings = automation;
        catalog = options;
        networks = names;
        missing = id !== null && found === null;
        if (found) accept(found);
        error = "";
      } catch (failure) {
        if (signal.aborted) return;
        if (isUnauthorized(failure)) onexpired();
        else if (!isPermissionDenied(failure)) error = errorMessage(failure);
      }
    },
  });

  function start(template: RuleTemplate | null, nodeId?: string | null): void {
    const created = draftFrom(template, "", nodeId);
    created.definition.scope.network_id = preferredNetwork(
      created.definition,
      networks,
      catalog?.radios,
    );
    drafts[NEW_RULE] = created;
    if (route === "rule-new") onvisit("/rules/new/edit");
  }

  let replacement = $state.raw<RuleTemplate | null | undefined>();
  function choose(template: RuleTemplate | null): void {
    if (drafts[NEW_RULE]) replacement = template;
    else start(template);
  }

  // A direct link to a new form starts an empty rule when no work was kept.
  $effect(() => {
    if (
      catalog &&
      ruleId === NEW_RULE &&
      route !== "rule-new" &&
      !drafts[NEW_RULE]
    )
      untrack(() => start(null));
  });

  function takeSuggestion(): void {
    const taken = suggestion;
    suggestion = null;
    const template = catalog?.templates.find(
      (item) => item.id === taken?.template,
    );
    if (taken && template) start(template, taken.nodeId);
  }
  // An unsaved new rule is never replaced without a question.
  $effect(() => {
    if (suggestion && catalog && !drafts[NEW_RULE]) untrack(takeSuggestion);
  });

  // The open rule and restored access need their data at once.
  $effect(() => {
    void ruleId;
    missing = false;
    if (canManage) untrack(() => refresh.requestPriority("all"));
    else {
      refresh.reset();
      rules = catalog = settings = detail = null;
      networks = [];
      review = null;
      replacement = undefined;
      error = status = switchError = "";
    }
  });
  // Runs, changes by others, and the engine reach the page with the event stream.
  $effect(() => {
    if (snapshot && canManage)
      untrack(() => {
        if (rules) refresh.requestBackground("all");
      });
  });
  let gone = false;
  onDestroy(() => {
    gone = true;
    refresh.dispose();
  });

  const keys = new MutationKey();
  /** The rule that a switch is changing. */
  let switching = $state("");
  let review = $state.raw<{ rule: RuleSummary; check: RuleCheck } | null>(null);
  let switchError = $state("");
  const hasEdits = (id: string): boolean => {
    const draft = drafts[id];
    return draft !== undefined && isEdited(draft);
  };

  /** Counts the changes of the page, so that a late answer knows its own. */
  let visits = 0;
  // A question belongs to the visit of the list where it was asked.
  $effect(() => {
    void path;
    untrack(() => {
      visits += 1;
      review = null;
      switchError = "";
    });
  });

  async function attempt(id: string, work: () => Promise<void>): Promise<void> {
    if (!canManage || switching) return;
    status = "";
    switching = id;
    switchError = "";
    try {
      await work();
      keys.reset();
    } catch (failure) {
      if (!gone && canManage) {
        if (isUnauthorized(failure)) onexpired();
        else {
          switchError = errorMessage(failure);
          // What the question showed is not what would start now.
          if (isRevisionConflict(failure)) review = null;
          // Another session can change it first, so show what it is now.
          refresh.requestPriority("all");
        }
      }
    } finally {
      if (!gone) switching = "";
    }
  }

  async function change(rule: RuleSummary, step: RuleChange): Promise<void> {
    const key = keys.forBody([rule.id, step, rule.revision]);
    const asked = visits;
    const next = await rulesApi.change(rule.id, step, rule.revision, key);
    if (gone || !canManage) return;
    accept(next);
    review = null;
    if (asked === visits)
      status =
        step === "enable"
          ? "Rule turned on."
          : rule.transmits
            ? "Rule turned off. Waiting requests were canceled."
            : "Rule turned off.";
  }

  async function toggle(rule: RuleSummary, on: boolean): Promise<void> {
    const asked = visits;
    let question: typeof review = null;
    await keepFocus(
      () =>
        attempt(rule.id, async () => {
          if (!on) return change(rule, "disable");
          const edit = `/rules/${rule.id}/edit`;
          if (hasEdits(rule.id)) return onvisit(edit);
          const next = await rulesApi.detail(rule.id);
          if (gone || !canManage || visits !== asked) return;
          accept(next);
          const { check, summary, draft } = next;
          if (summary.revision !== rule.revision) {
            switchError =
              "This rule changed elsewhere. Check the changes and try again.";
            return;
          }
          if (hasEdits(rule.id)) return onvisit(edit);
          if (problem(check)) {
            if (!ruleId) onvisit(`/rules/${rule.id}`);
            return;
          }
          if (!transmits(draft)) return change(summary, "enable");
          question = { rule: { ...summary, name: draft.name }, check };
        }),
      [pageHeading],
    );
    // Ask after the read has ended, because its buttons wait for a running change.
    if (question && !gone && canManage && visits === asked) review = question;
  }

  function remove(rule: RuleSummary): Promise<void> {
    const asked = visits;
    return attempt(rule.id, async () => {
      await rulesApi.remove(
        rule.id,
        rule.revision,
        keys.forBody([rule.id, "delete", rule.revision]),
      );
      if (gone || !canManage) return;
      delete drafts[rule.id];
      if (rules) rules = rules.filter((item) => item.id !== rule.id);
      if (gone || asked !== visits) return;
      detail = null;
      announcement = "Rule deleted.";
      onvisit("/rules");
    });
  }

  function saved(next: RuleDetail): void {
    if (gone || !canManage) return;
    accept(next);
    if (ruleId === NEW_RULE) delete drafts[NEW_RULE];
    if (next.check.issues.length) {
      if (ruleId === NEW_RULE) {
        announcement = "Rule saved. Correct the problems before turning it on.";
        onvisit(`/rules/${next.summary.id}/edit`);
      }
      return;
    }
    announcement =
      next.summary.status === "enabled" && next.summary.draft_changed
        ? "Rule saved. Run saved changes to use the new version."
        : "Rule saved.";
    onvisit(`/rules/${next.summary.id}`);
  }
</script>

{#if !canManage}
  <section class="panel">
    <h1 id="page-heading" tabindex="-1">Rules</h1>
    <AccessDenied {onrecheck}>
      This page needs an account that can change rules and alerts.
    </AccessDenied>
  </section>
{:else}
  <div class="page-parts rules-page">
    {#if ruleId === null}
      <section class="page-column" aria-label="Your rules">
        <h1 id="page-heading" tabindex="-1">Rules</h1>
        <p class="metadata">What BunnyUI does on its own.</p>
        <p class="action-status" role="status">{status}</p>
        <p class="field-error" role="alert">
          {error || (review ? "" : switchError)}
        </p>
        {#if error}<Button onclick={() => refresh.requestPriority("all")}>
            Reload rules
          </Button>{/if}
        {#if rules && settings && catalog}
          <AutomationPanel
            bind:form={budgets}
            {settings}
            limits={catalog.limits}
            {networks}
            canCommand={permissions.includes("radio:command")}
            isAdmin={permissions.includes("admin")}
            onreload={() => refresh.requestPriority("all")}
            onsaved={(next) => {
              settings = next;
              refresh.requestPriority("all");
            }}
            {onexpired}
          >
            {#if rules.length}
              <RuleList
                {rules}
                networkName={(id) =>
                  networks.length > 1
                    ? (networks.find((network) => network.id === id)?.name ??
                      "No mesh group selected")
                    : ""}
                edited={hasEdits}
                pending={switching}
                onswitch={toggle}
                {onnavigate}
              />
            {:else}<p>No rules yet.</p>{/if}
            <div class="actions">
              <a
                class="ui-button button-primary"
                href="/rules/new"
                onclick={(event) => onnavigate(event, "/rules/new")}
              >
                New rule
              </a>
            </div>
          </AutomationPanel>
        {:else if !error}<p class="action-status" role="status">
            Loading rules…
          </p>{/if}
      </section>
    {:else}
      <section class="page-column" aria-label={heading}>
        <h1 id="page-heading" class="rule-title" tabindex="-1">
          {#if route === "rule"}<bdi>{heading}</bdi>{:else}{heading}{/if}
        </h1>
        {#if error}<p class="field-error" role="alert">{error}</p>
          <Button onclick={() => refresh.requestPriority("all")}>
            Reload rule
          </Button>{/if}
        {#if missing}
          <Notice title="This rule does not exist">
            It may have been deleted. Go back to Rules to choose another one.
          </Notice>
        {:else if !catalog || !settings || (ruleId !== NEW_RULE && !current)}
          {#if !error}<p class="action-status" role="status">
              Loading rule…
            </p>{/if}
        {:else if current && route === "rule-activity"}
          {#key ruleId}<RuleActivity
              rule={current.summary}
              channels={channelNames(
                catalog.channels ?? [],
                current.summary.network_id,
              )}
              {onexpired}
            />{/key}
        {:else if current && route === "rule"}
          <RuleOverview
            detail={current}
            edited={hasEdits(ruleId)}
            {settings}
            canSend={permissions.includes("admin") &&
              permissions.includes("radio:command")}
            pending={switching}
            {status}
            error={review ? "" : switchError}
            {onnavigate}
            onswitch={toggle}
            onremove={remove}
            {onexpired}
            onreload={() => refresh.requestPriority("all")}
          />
        {:else if route === "rule-new"}
          <NewRule {catalog} resume={!!drafts[NEW_RULE]} onchoose={choose} />
        {:else if drafts[ruleId]}
          {const form = $derived(drafts[ruleId]!.definition)}
          {#if route === "rule-json" || route === "rule-new-json"}
            <RuleJsonPage
              bind:definition={drafts[ruleId]!.definition}
              {onexpired}
            />
          {:else if route === "rule-preview" && current}
            <p class="metadata">
              <bdi>{form.name || "Rule without a name"}</bdi>
            </p>
            <PreviewPanel
              definition={form}
              {ruleId}
              check={hasEdits(ruleId) ? null : current.check}
              nodes={(snapshot?.nodes ?? []).filter(
                (node) => node.network_id === form.scope.network_id,
              )}
              sources={sources.filter(
                (source) => source.network_id === form.scope.network_id,
              )}
              {onnavigate}
              {onexpired}
            />
          {:else}
            {#key ruleId}
              <RuleEditor
                bind:draft={drafts[ruleId]!}
                detail={current}
                conflict={conflict && current !== null}
                {catalog}
                {networks}
                nodes={snapshot?.nodes ?? []}
                {sources}
                {path}
                initialStatus={status}
                onsaved={saved}
                ondiscard={() => {
                  if (!ruleId) return;
                  delete drafts[ruleId];
                  if (ruleId === NEW_RULE) onvisit("/rules/new");
                  else if (detail) accept(detail);
                }}
                {onexpired}
              />
            {/key}
          {/if}
        {/if}
      </section>
    {/if}
  </div>
{/if}

<ConfirmDialog
  open={canManage &&
    route === "rule-new" &&
    (suggestion !== null || replacement !== undefined) &&
    Boolean(drafts[NEW_RULE])}
  title="Replace your unsaved new rule?"
  description="You already have a new rule that is not saved. The new starting point takes its place."
  action="Replace unsaved rule"
  onconfirm={() => {
    if (replacement !== undefined) start(replacement);
    else takeSuggestion();
    replacement = undefined;
  }}
  oncancel={() => {
    suggestion = null;
    replacement = undefined;
  }}
/>
<EnableReview
  open={canManage && review !== null}
  name={review?.rule.name ?? ""}
  check={review?.check ?? null}
  {settings}
  pending={switching !== ""}
  error={switchError}
  onconfirm={() => {
    const rule = review?.rule;
    if (rule && !hasEdits(rule.id))
      void attempt(rule.id, () => change(rule, "enable"));
  }}
  oncancel={() => {
    review = null;
    switchError = "";
  }}
/>
