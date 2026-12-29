<script lang="ts">
  import type {
    EvidenceView,
    Fact,
    RunView,
    Subject,
  } from "../../shared/analysis-api";
  import { pluralize } from "../../shared/format";
  import Button from "../../ui/Button.svelte";
  import EventItem from "./EventItem.svelte";
  import FactItem from "./FactItem.svelte";
  import {
    citedNames,
    evidenceSubject,
    evidenceTitle,
    listedEvidence,
  } from "./evidence";
  import type { Names } from "./labels";

  let {
    run,
    names,
    itemId,
    onback,
    onreveal,
  }: {
    run: RunView;
    names: Names;
    /** The element ID of one item, which a citation in the answer moves to. */
    itemId: (name: string) => string;
    onback: () => void;
    /** Selects the node or the link in the workspace, and says what happened. */
    onreveal?: (subject: Subject) => string;
  } = $props();
  let revealed = $state("");

  const cited = $derived(citedNames(run));
  const { used, others } = $derived(listedEvidence(run));
  const facts = $derived(
    new Map(
      run.evidence
        .flatMap((item) => (item.fact ? [item.fact] : []))
        .map((fact) => [fact.id, fact]),
    ),
  );
  const parentsOf = (fact: Fact): Fact[] =>
    (fact.parents ?? []).flatMap((id) => facts.get(id) ?? []);
</script>

{#snippet reveal(item: EvidenceView)}
  {const subject = $derived(evidenceSubject(item))}
  {#if onreveal && subject && (subject.node_id || subject.transmitter)}
    <Button
      variant="quiet"
      aria-label={`Show on the map: ${evidenceTitle(item, names)}`}
      onclick={() => (revealed = onreveal(subject))}
    >
      Show on the map
    </Button>
  {/if}
{/snippet}

{#snippet list(items: EvidenceView[])}
  <ol class="analysis-rows">
    {#each items as item (item.name)}
      <li
        id={itemId(item.name)}
        class="evidence-item"
        tabindex="-1"
        aria-label={`Evidence ${item.name}: ${evidenceTitle(item, names)}`}
      >
        <span class="evidence-name">{item.name}</span>
        <div>
          {#if item.fact}<FactItem
              fact={item.fact}
              parents={parentsOf(item.fact)}
              asked={run.scope.window}
              {names}
            />
          {:else if item.event}<EventItem event={item.event} {names} />
          {:else}<p>
              {evidenceTitle(item, names)}. The chart shows its values.
            </p>
          {/if}
          <div class="evidence-actions">
            {@render reveal(item)}
            {#if cited.has(item.name)}<Button variant="quiet" onclick={onback}>
                Back to the answer
              </Button>{/if}
          </div>
        </div>
      </li>
    {/each}
  </ol>
{/snippet}

<p class="action-status" role="status">{revealed}</p>
{#if used.length}
  <section aria-label="Evidence of the answer">
    <h3>Evidence of the answer</h3>
    {@render list(used)}
  </section>
{/if}
{#if others.length}
  <details open={!used.length || undefined}>
    <summary>
      {used.length ? "Other calculated facts" : "Calculated facts"} ({pluralize(
        others.length,
        "item",
      )})
    </summary>
    {@render list(others)}
  </details>
{/if}
