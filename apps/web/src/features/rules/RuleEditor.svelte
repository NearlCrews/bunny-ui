<script module lang="ts">
  import { MutationKey } from "../../shared/api";
  /** A new rule that is saved again after a person left too early is still one rule. */
  const creation = new MutationKey();
</script>

<script lang="ts">
  import { onDestroy, onMount, tick } from "svelte";
  import {
    ApiError,
    errorMessage,
    isRevisionConflict,
    isUnauthorized,
  } from "../../shared/api";
  import {
    type RuleCatalog,
    type RuleDetail,
    rulesApi,
  } from "../../shared/rules-api";
  import type { Network } from "../../shared/sources-api";
  import type { MeshNode, MeshSource } from "../../shared/types";
  import Advanced from "../../ui/Advanced.svelte";
  import Button from "../../ui/Button.svelte";
  import ConfirmDialog from "../../ui/ConfirmDialog.svelte";
  import Notice from "../../ui/Notice.svelte";
  import ActionFields from "./ActionFields.svelte";
  import ChoiceSet from "./ChoiceSet.svelte";
  import ConditionTree from "./ConditionTree.svelte";
  import PolicyFields from "./PolicyFields.svelte";
  import RequestFields from "./RequestFields.svelte";
  import RuleField from "./RuleField.svelte";
  import RunLimitField from "./RunLimitField.svelte";
  import SelectField from "./SelectField.svelte";
  import TriggerFields from "./TriggerFields.svelte";
  import { isEdited, type RuleDraft, storedDraft, transmits } from "./draft";
  import { shareRuleForm } from "./form";
  import { channelNames } from "./channels";
  import { issueLabels, label } from "./labels";

  let {
    draft = $bindable(),
    detail,
    conflict,
    catalog,
    networks,
    nodes,
    sources,
    path,
    initialStatus,
    onsaved,
    ondiscard,
    onexpired,
  }: {
    draft: RuleDraft;
    /** Null until the rule is saved for the first time. */
    detail: RuleDetail | null;
    /** Another person saved a different draft after these edits started. */
    conflict: boolean;
    catalog: RuleCatalog;
    networks: readonly Network[];
    nodes: readonly MeshNode[];
    sources: readonly MeshSource[];
    path: string;
    initialStatus: string;
    onsaved: (detail: RuleDetail) => void;
    ondiscard: () => void;
    onexpired: () => void;
  } = $props();
  const uid = $props.id();
  const keys = new MutationKey();
  let tried = $state(false);
  let refused = $state.raw<ApiError["errors"]>([]);
  let busy = $state(false);
  let error = $state("");
  let status = $state("");
  let discard = $state(false);
  let root = $state<HTMLElement>();
  const definition = $derived(draft.definition);
  const kind = $derived(definition.trigger.kind ?? "message");
  const rule = $derived(detail?.summary ?? null);
  const edited = $derived(isEdited(draft));
  const check = $derived(edited && !tried ? null : detail?.check);
  const problems = $derived(
    new Map([
      ...(check?.issues ?? []).map(
        (item) => [item.path, label(issueLabels, item.code)] as const,
      ),
      ...refused.map((item) => [item.field, item.message] as const),
    ]),
  );
  const channels = $derived(
    channelNames(catalog.channels ?? [], definition.scope.network_id),
  );
  const networkNodes = $derived(
    nodes.filter((node) => node.network_id === definition.scope.network_id),
  );
  const networkSources = $derived(
    sources.filter(
      (source) => source.network_id === definition.scope.network_id,
    ),
  );
  /** A selected source that left the network stays listed, so that it can be cleared. */
  const sourceOptions = $derived([
    ...networkSources.map(({ id, name }) => ({ value: id, label: name })),
    ...(definition.scope.source_ids ?? [])
      .filter((id) => !networkSources.some((source) => source.id === id))
      .map((id) => ({ value: id, label: `${id} (not in this mesh group)` })),
  ]);
  const radios = $derived(
    (catalog.radios ?? []).filter(
      (radio) =>
        radio.network_id === definition.scope.network_id &&
        (!definition.scope.source_ids?.length ||
          definition.scope.source_ids.includes(radio.id)),
    ),
  );
  const requests = $derived(
    definition.actions.flatMap((action, index) =>
      action.kind === "request" ? [index] : [],
    ),
  );

  shareRuleForm({
    get disabled() {
      return busy;
    },
    get catalog() {
      return catalog;
    },
    get nodes() {
      return networkNodes;
    },
    get sources() {
      return networkSources;
    },
    get channels() {
      return channels;
    },
    problem: (path) => problems.get(path) ?? "",
  });

  let gone = false;
  onDestroy(() => {
    gone = true;
  });
  onMount(() => {
    if (initialStatus) {
      status = initialStatus;
      tried = true;
      void showProblems();
    }
  });

  async function showProblems(): Promise<void> {
    await tick();
    const field = root?.querySelector<HTMLElement>(
      "[aria-invalid='true'], [data-invalid]",
    );
    const closed = field?.closest("details");
    if (closed) closed.open = true;
    (field ?? root?.querySelector<HTMLElement>(".rule-problems"))?.focus();
  }

  function hasUnfinishedNumber(): boolean {
    const field = Array.from(
      root?.querySelectorAll<HTMLInputElement>('input[type="number"]') ?? [],
    ).find((input) => input.validity.badInput);
    if (!field) return false;
    const closed = field.closest("details");
    if (closed) closed.open = true;
    field.reportValidity();
    return true;
  }

  async function save(): Promise<void> {
    if (hasUnfinishedNumber()) return;
    if (busy || conflict) return;
    busy = true;
    tried = true;
    refused = [];
    error = status = "";
    const control = document.activeElement;
    try {
      const value = $state.snapshot(definition) as typeof definition;
      const next =
        rule && draft.revision !== null
          ? await rulesApi.save(
              rule.id,
              value,
              draft.revision,
              keys.forBody([rule.id, value, draft.revision]),
            )
          : await rulesApi.create(value, draft.origin, creation.forBody(value));
      if (gone) return;
      keys.reset();
      creation.reset();
      draft = storedDraft(next.draft, next.summary.revision);
      if (next.check.issues.length)
        status = "Rule saved. Correct the problems before turning it on.";
      onsaved(next);
    } catch (failure) {
      if (isUnauthorized(failure)) onexpired();
      else {
        error = errorMessage(failure);
        if (failure instanceof ApiError) refused = failure.errors;
        if (isRevisionConflict(failure))
          error = "This rule changed elsewhere. Reload the rule before saving.";
      }
    } finally {
      busy = false;
    }
    await tick();
    if (gone) return;
    if (problems.size) await showProblems();
    else if (
      document.activeElement === document.body &&
      control instanceof HTMLElement
    )
      control.focus();
  }
</script>

<div class="rule-editor" bind:this={root}>
  {#if conflict}
    <Notice title="This rule changed elsewhere" tone="error">
      Another session saved different changes. Discard yours to load them. To
      keep your work, copy the rule as JSON first.
    </Notice>
  {/if}
  <form
    class="rule-form"
    data-text="kept"
    novalidate
    onsubmit={(event) => {
      event.preventDefault();
      void save();
    }}
  >
    {#if problems.size && tried}
      <div class="rule-problems" tabindex="-1">
        <strong>Correct these before you turn on the rule</strong>
        <ul>
          {#each problems as [path, text] (path)}<li>{text}</li>{/each}
        </ul>
      </div>
    {/if}
    <div class="rule-fields">
      <RuleField label="Rule name" path="name">
        {#snippet children(attributes)}
          <input
            {...attributes}
            autocomplete="off"
            maxlength={catalog.limits.name_characters}
            bind:value={draft.definition.name}
          />
        {/snippet}
      </RuleField>
      <!-- With one mesh there is nothing to choose. -->
      {#if networks.length !== 1 || definition.scope.network_id !== networks[0]?.id}
        <SelectField
          label="Mesh group"
          path="scope.network_id"
          value={definition.scope.network_id}
          options={networks.map((network) => network.id)}
          labels={Object.fromEntries(
            networks.map((network) => [network.id, network.name]),
          )}
          placeholder="Select a mesh group"
          onchange={(id) => {
            draft.definition.scope.network_id = id;
            draft.definition.scope.source_ids = [];
          }}
        />
      {/if}
    </div>
    <section class="rule-part" aria-labelledby={`${uid}-when`}>
      <h2 id={`${uid}-when`}>When</h2>
      <TriggerFields bind:trigger={draft.definition.trigger} />
    </section>
    <section class="rule-part" aria-labelledby={`${uid}-if`}>
      <h2 id={`${uid}-if`}>If</h2>
      <ConditionTree bind:tree={draft.definition.conditions} trigger={kind} />
    </section>
    <section class="rule-part" aria-labelledby={`${uid}-then`}>
      <h2 id={`${uid}-then`}>Then</h2>
      <ActionFields bind:actions={draft.definition.actions} trigger={kind} />
      {#if draft.definition.policy}
        <RunLimitField bind:policy={draft.definition.policy} />
      {/if}
    </section>
    <Advanced
      label={transmits(definition)
        ? "Advanced: wait time, radio options, and JSON"
        : "Advanced: wait time and JSON"}
    >
      {#if draft.definition.policy}
        <PolicyFields
          bind:policy={draft.definition.policy}
          trigger={kind}
          actions={definition.actions}
          radioCount={radios.length}
        >
          {#if networkSources.length > 1 || definition.scope.source_ids?.length || problems.has("scope.source_ids")}
            <ChoiceSet
              legend="Only these connections"
              path="scope.source_ids"
              hint="Select none to use every connection in this mesh group."
              empty={definition.scope.network_id
                ? "This mesh group has no Meshtastic connections."
                : "Select a mesh group first."}
              options={sourceOptions}
              bind:values={
                () => definition.scope.source_ids ?? [],
                (values) => {
                  draft.definition.scope.source_ids = values;
                }
              }
            />
          {/if}
          {#each requests as index (index)}
            {const action = $derived(draft.definition.actions[index])}
            {#if action?.kind === "request"}
              <RequestFields
                bind:action={() => action, () => undefined}
                path={`actions.${index}`}
                {radios}
              />
            {/if}
          {/each}
        </PolicyFields>
      {/if}
      <a class="text-link" href={path + "/json"}>Rule as JSON</a>
    </Advanced>
    <div class="actions">
      <Button
        variant="primary"
        type="submit"
        pending={busy}
        disabled={conflict}
      >
        {rule ? "Save changes" : "Save rule"}
      </Button>
      {#if edited}<Button
          variant="quiet"
          disabled={busy}
          onclick={() => (discard = true)}
        >
          Discard changes
        </Button>{/if}
    </div>
  </form>
  <p class="action-status" role="status">{status}</p>
  <p class="field-error" role="alert">{error}</p>
</div>
<ConfirmDialog
  open={discard}
  title="Discard your changes?"
  action="Discard changes"
  description={rule
    ? "The form returns to what you saved last."
    : "This rule was never saved, so all of it is lost."}
  focusFallback={() => document.getElementById("page-heading")}
  onconfirm={() => {
    discard = false;
    tried = false;
    refused = [];
    error = status = "";
    ondiscard();
  }}
  oncancel={() => (discard = false)}
/>
