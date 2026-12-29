<script lang="ts">
  import type { ConditionGroup, RuleCondition } from "../../shared/rules-api";
  import Button from "../../ui/Button.svelte";
  import ConditionRow from "./ConditionRow.svelte";
  import ConditionTree from "./ConditionTree.svelte";
  import SelectField from "./SelectField.svelte";
  import { defaultCondition, fieldBlock, levels, negated } from "./draft";
  import { removeEntry } from "./focus";
  import { ruleForm } from "./form";

  let {
    tree = $bindable(),
    path = "conditions",
    trigger,
    depth = 1,
  }: {
    tree: ConditionGroup;
    path?: string;
    trigger: string;
    /** The level of this group, as the service counts groups and negations. */
    depth?: number;
  } = $props();
  const uid = $props.id();
  const form = ruleForm();
  const problem = $derived(form.problem(path));
  const limit = $derived(form.catalog.limits.condition_depth);

  /** The condition inside any number of negations, with its path and level. */
  function inner(
    item: RuleCondition,
    itemPath: string,
    level: number,
  ): {
    item: Exclude<RuleCondition, { kind?: "not" }>;
    path: string;
    level: number;
  } {
    return negated(item)
      ? inner(item.item, `${itemPath}.item`, level + 1)
      : { item, path: itemPath, level };
  }

  function replace(index: number, next: RuleCondition): void {
    const current = tree.items[index];
    if (!current) return;
    tree.items[index] = negated(current) ? { kind: "not", item: next } : next;
  }

  function firstField(): string {
    return (
      form.catalog.fields.find(
        (option) => !fieldBlock(option.field, trigger, form.catalog),
      )?.field ?? "local_time"
    );
  }
</script>

{#if tree.items.length > 1 || depth > 1}
  <SelectField
    label="Match"
    value={tree.match}
    options={["all", "any"]}
    labels={{ all: "All of these conditions", any: "Any of these conditions" }}
    onchange={(match) => {
      tree.match = match;
    }}
  />
{/if}
{#if tree.items.length}
  <ol class="rule-items">
    {#each tree.items as item, index (index)}
      {const shown = $derived(inner(item, `${path}.items.${index}`, depth + 1))}
      {const full = $derived(
        !negated(item) && depth + 1 + levels(item) > limit,
      )}
      {const grouped = $derived(shown.item.kind === "group")}
      {const name = $derived(
        `${depth > 1 ? "nested " : ""}${grouped ? "group" : "condition"} ${index + 1}`,
      )}
      <li class="rule-item" aria-label={name}>
        {#if shown.item.kind === "group"}
          <ConditionTree
            bind:tree={
              () => shown.item as ConditionGroup, (next) => replace(index, next)
            }
            path={shown.path}
            {trigger}
            depth={shown.level}
          />
        {:else}
          <ConditionRow
            bind:item={
              () => shown.item as Exclude<typeof shown.item, ConditionGroup>,
              (next) => replace(index, next)
            }
            path={shown.path}
            {trigger}
          />
        {/if}
        <div class="rule-item-actions">
          <label class="rule-check">
            <input
              type="checkbox"
              disabled={form.disabled || full}
              aria-describedby={full ? `${uid}-${index}-full` : undefined}
              checked={negated(item)}
              onchange={(event) => {
                tree.items[index] = event.currentTarget.checked
                  ? { kind: "not", item: shown.item }
                  : shown.item;
              }}
            />
            <span>{grouped ? "Group must not match" : "Must not match"}</span>
          </label>
          <Button
            variant="quiet"
            disabled={form.disabled}
            aria-label={`Remove ${name}`}
            data-remove
            onclick={(event) =>
              void removeEntry(event, () => tree.items.splice(index, 1))}
          >
            {grouped ? "Remove group" : "Remove"}
          </Button>
        </div>
        {#if full}<p class="field-hint" id={`${uid}-${index}-full`}>
            Conditions can be nested {limit} levels deep. “Must not match” needs one
            more.
          </p>{/if}
      </li>
    {/each}
  </ol>
{/if}
{#if problem}<p class="field-error">{problem}</p>{/if}
<div class="rule-add">
  <Button
    disabled={form.disabled || depth >= limit}
    aria-describedby={depth >= limit ? `${uid}-deepest` : undefined}
    data-add
    onclick={() => {
      tree.items.push(defaultCondition(firstField()));
    }}
  >
    Add a condition
  </Button>
  {#if tree.items.length && depth + 2 <= limit}
    <Button
      variant="quiet"
      disabled={form.disabled}
      onclick={() => {
        tree.items.push({
          kind: "group",
          match: tree.match === "all" ? "any" : "all",
          items: [defaultCondition(firstField())],
        });
      }}
    >
      Add a group
    </Button>
  {/if}
</div>
{#if depth >= limit}<p class="field-hint" id={`${uid}-deepest`}>
    Conditions can be nested {limit} levels deep, so nothing fits in this group.
  </p>{/if}
