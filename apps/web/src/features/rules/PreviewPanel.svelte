<script lang="ts">
  import { errorMessage, isUnauthorized } from "../../shared/api";
  import { dateTime } from "../../shared/format";
  import {
    rulesApi,
    type RuleDefinition,
    type RuleCheck,
    type RulePreview,
  } from "../../shared/rules-api";
  import { chosenRadio, radioChoices } from "../../shared/radio-choice";
  import type { MeshNode, MeshSource } from "../../shared/types";
  import { limitField } from "../../shared/text-limit";
  import LinkButton from "../../ui/LinkButton.svelte";
  import { issueLabels } from "./labels";
  import { keepFocus, pageHeading } from "../../shared/focus";
  import Button from "../../ui/Button.svelte";
  import Notice from "../../ui/Notice.svelte";
  import RadioField from "../../ui/RadioField.svelte";
  import TextCount from "../../ui/TextCount.svelte";
  import PlanActions from "./PlanActions.svelte";
  import { airtime, concernsNode, isSchedule, previewSamples } from "./draft";
  import { fieldLabels, label, previewLabels, reasonLabels } from "./labels";

  /** A message on the mesh holds this many bytes. */
  const MAX_TEXT = 200;

  let {
    definition,
    ruleId,
    nodes,
    sources,
    check,
    onnavigate,
    onexpired,
  }: {
    definition: RuleDefinition;
    ruleId: string | null;
    nodes: readonly MeshNode[];
    sources: readonly MeshSource[];
    check: RuleCheck | null;
    onnavigate: (event: MouseEvent, href: string) => void;
    onexpired: () => void;
  } = $props();
  const uid = $props.id();
  let result = $state.raw<RulePreview | null>(null);
  let previewed = $state("");
  let pending = $state(false);
  let error = $state("");
  /** Unset until the person picks or types a radio. */
  let entry = $state<string>();
  let listed = false;
  let unknown = $state("");
  let source = $state("");
  let text = $state("ping");
  let request: AbortController | null = null;
  const kind = $derived(definition.trigger.kind ?? "");
  const needsSource = $derived(kind === "message" || kind === "source_health");
  const current = $derived(JSON.stringify(definition));
  /** A choice counts only while its list still offers it. */
  const chosen = (
    options: ReadonlyArray<{ id: string }>,
    ...ids: string[]
  ): string =>
    ids.find((id) => options.some((option) => option.id === id)) ??
    options[0]?.id ??
    "";
  const choices = $derived(radioChoices(nodes));
  /** A picked radio that is not in another mesh group makes room for one that is. */
  const typed = $derived(
    entry === undefined || (listed && !chosenRadio(choices, entry))
      ? (choices[0]?.[0] ?? "")
      : entry,
  );
  const sender = $derived(chosenRadio(choices, typed)?.id ?? "");
  const receiver = $derived(
    chosen(sources, source, ...(definition.scope.source_ids ?? [])),
  );

  /** Evaluate the definition as it is shown, saved or not. Nothing is sent. */
  let checked = $state.raw<RuleCheck | null>(null);
  const issues = $derived((checked ?? check)?.issues ?? []);
  $effect(() => {
    if (check) return;
    const controller = new AbortController();
    rulesApi
      .validate(definition, controller.signal)
      .then((value) => {
        if (!controller.signal.aborted) checked = value;
      })
      .catch((failure: unknown) => {
        if (controller.signal.aborted) return;
        if (isUnauthorized(failure)) onexpired();
        else error = errorMessage(failure);
      });
    return () => controller.abort();
  });
  async function run(): Promise<void> {
    if (!isSchedule(kind) && concernsNode(kind) && typed && !sender) {
      unknown = "Choose a radio from the list.";
      document.getElementById(`${uid}-node`)?.focus();
      return;
    }
    request?.abort();
    const controller = new AbortController();
    request = controller;
    pending = true;
    error = "";
    const evaluated = current;
    // What was chosen at the press counts, not a change during the check.
    const samples = previewSamples(definition, {
      nodeId: sender,
      sourceId: receiver,
      text,
    });
    try {
      const validation = await rulesApi.validate(definition, controller.signal);
      if (controller.signal.aborted) return;
      checked = validation;
      if (validation.issues.length) return;
      const next = await rulesApi.preview(
        definition,
        ruleId,
        samples,
        controller.signal,
      );
      if (controller.signal.aborted) return;
      result = next;
      previewed = evaluated;
    } catch (failure) {
      if (controller.signal.aborted) return;
      if (isUnauthorized(failure)) onexpired();
      else error = errorMessage(failure);
    } finally {
      if (!controller.signal.aborted) pending = false;
    }
  }
  $effect(() => () => request?.abort());
</script>

<section class="rule-preview" aria-label="Preview results" data-text="sample">
  {#if issues.length}
    <Notice title="Fix this rule before you preview">
      <ul>
        {#each issues as issue (issue.path + issue.code)}<li>
            {label(issueLabels, issue.code)}
          </li>{/each}
      </ul>
      <LinkButton variant="primary" href={`/rules/${ruleId}/edit`} {onnavigate}>
        Edit rule
      </LinkButton>
    </Notice>
  {:else}
    <p class="rule-dry-run">
      <strong>Dry run.</strong> Nothing is sent or saved.
    </p>
    {#if isSchedule(kind)}
      <p class="field-hint">
        The preview shows the next five times that this rule runs.
      </p>
    {:else}
      <div class="rule-preview-input">
        {#if concernsNode(kind)}
          <RadioField
            id={`${uid}-node`}
            label={kind === "message" ? "Message from" : "Radio"}
            {nodes}
            hint={nodes.length ? "" : "BunnyUI has not heard a radio yet."}
            bind:value={
              () => typed,
              (value) => {
                entry = value;
                listed = !!chosenRadio(choices, value);
                unknown = "";
              }
            }
            error={unknown}
          />
        {/if}
        {#if needsSource}
          <div class="ui-field">
            <label for={`${uid}-source`}>
              {kind === "message" ? "Heard by" : "Connection"}
            </label>
            <select
              id={`${uid}-source`}
              bind:value={() => receiver, (id) => (source = id)}
            >
              {#each sources as option (option.id)}
                <option value={option.id}>{option.name}</option>
              {:else}<option value="">No connections</option>{/each}
            </select>
          </div>
        {/if}
        {#if kind === "message"}
          <div class="ui-field">
            <label for={`${uid}-text`}>Message text</label>
            <input
              id={`${uid}-text`}
              autocomplete="off"
              aria-describedby={`${uid}-text-size`}
              value={text}
              oninput={(event) => {
                text = limitField(event.currentTarget, text, MAX_TEXT);
              }}
            />
            <TextCount id={`${uid}-text-size`} {text} limit={MAX_TEXT} />
          </div>
        {/if}
      </div>
    {/if}
    <div class="actions">
      <Button
        variant="primary"
        {pending}
        onclick={() => void keepFocus(run, [pageHeading])}
      >
        {result ? "Run preview again" : "Run preview"}
      </Button>
    </div>
    <p class="action-status" role="status">
      {pending
        ? "Evaluating the rule…"
        : result && previewed !== current
          ? "The rule changed after this preview."
          : ""}
    </p>
    <p class="field-error" role="alert">{error}</p>
    {#if result}
      <ol class="rule-steps">
        {#each result.steps as step, index (index)}
          <li data-outcome={step.outcome}>
            <h2>
              <span class="status-label">
                {label(previewLabels, step.outcome)}
              </span>
              {step.label || "Scheduled run"}
            </h2>
            <p class="metadata">{dateTime(step.at)}</p>
            {#if step.reason}<p>{label(reasonLabels, step.reason)}</p>{/if}
            {#if step.plan?.actions?.length}<PlanActions
                actions={step.plan.actions}
                planned
              />{/if}
            {#if step.plan?.next_at && !step.plan.actions?.some((action) => action.next_at)}
              <p>Can run again {dateTime(step.plan.next_at)}</p>
            {/if}
            {#if step.plan?.conditions?.length}
              <ul class="rule-attempts">
                {#each step.plan.conditions as condition (condition.path)}
                  <li>
                    {label(fieldLabels, condition.field)}: {condition.result ===
                    null
                      ? "Unknown"
                      : condition.result
                        ? "Matches"
                        : "Does not match"}
                  </li>
                {/each}
              </ul>
            {/if}
          </li>
        {/each}
      </ol>
      <p class="metadata">
        Automation airtime in the hour before: {airtime(
          result.airtime_before_ms,
        )}. With these runs: {airtime(result.airtime_after_ms)}.
      </p>
      {#if result.unknown_nodes.length}
        <Notice title="Some radios are unknown">
          {result.unknown_nodes.join(", ")}
        </Notice>
      {/if}
    {/if}
  {/if}
</section>
