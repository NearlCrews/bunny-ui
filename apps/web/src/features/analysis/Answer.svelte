<script lang="ts">
  import type { Snippet } from "svelte";
  import type {
    AnswerView,
    EvidenceView,
    FindingView,
    Part,
  } from "../../shared/analysis-api";
  import Advanced from "../../ui/Advanced.svelte";
  import Button from "../../ui/Button.svelte";
  import { evidenceTitle } from "./evidence";
  import type { Names } from "./labels";

  let {
    answer,
    scripted,
    open = $bindable(),
    children,
    evidence,
    names,
    oncite,
    onrule,
  }: {
    answer: AnswerView;
    scripted: boolean;
    /** Whether the facts are shown. */
    open: boolean;
    children: Snippet;
    evidence: readonly EvidenceView[];
    names: Names;
    oncite: (name: string, from: HTMLElement) => void;
    /** Opens the rule builder. Nothing is saved or enabled there. */
    onrule?: (template: string, nodeId: string | null) => void;
  } = $props();

  const ORDER: Array<{ kind: FindingView["kind"]; label: string }> = [
    { kind: "observed", label: "Observed" },
    { kind: "association", label: "At the same time" },
    { kind: "forecast_context", label: "Weather forecast" },
    { kind: "hypothesis", label: "Possible explanation" },
  ];
  const items = $derived(new Map(evidence.map((item) => [item.name, item])));
  const findings = $derived(
    ORDER.flatMap(({ kind, label }) =>
      answer.findings
        .filter((finding) => finding.kind === kind)
        .map((finding) => ({ finding, label })),
    ),
  );
  const inText = (parts: readonly Part[]): Set<string | null | undefined> =>
    new Set(
      parts.filter((part) => part.kind === "evidence").map((part) => part.ref),
    );
  /** Evidence that a text cites without showing its value. */
  const rest = (parts: readonly Part[], cited: readonly string[]): string[] => {
    const shown = inText(parts);
    return cited.filter((name) => !shown.has(name));
  };
  const title = (name: string): string => {
    const item = items.get(name);
    return item ? evidenceTitle(item, names) : name;
  };
</script>

{#snippet cite(name: string, text: string)}<button
    type="button"
    class="citation"
    aria-label={`${text}, open fact ${name}: ${title(name)}`}
    onclick={(event) => oncite(name, event.currentTarget)}
  >
    {text}
  </button>{/snippet}

{#snippet prose(
  parts: readonly Part[],
)}{#each parts as part, index (index)}{#if part.kind === "evidence" && part.ref}{@render cite(
        part.ref,
        part.text,
      )}{:else if part.kind === "text"}{part.text}{:else}<bdi
        class="analysis-subject"
      >
        {part.text}
      </bdi>{/if}{/each}{/snippet}

{#snippet sources(parts: readonly Part[], cited: readonly string[])}
  {const left = $derived(rest(parts, cited))}
  {#if left.length}<p class="metadata citations">
      Facts: {#each left as name (name)}{@render cite(name, name)}{/each}
    </p>{/if}
{/snippet}

<div class="answer-box">
  <p class="metadata">
    {scripted ? "Scripted answer" : "AI answer"}, from what BunnyUI recorded
  </p>
  <p>{@render prose(answer.summary)}</p>
  {@render sources(answer.summary, answer.evidence)}
  {#if answer.cannot_conclude.length}<p class="metadata">
      What this does not show: {@render prose(answer.cannot_conclude)}
    </p>{/if}
</div>
<Advanced label="The facts behind this answer" bind:open>
  {#if findings.length}
    <section class="answer-section" aria-label="Findings">
      <h3>Findings</h3>
      <ul class="analysis-rows">
        {#each findings as { finding, label }, index (index)}
          <li class="finding" data-finding={finding.kind}>
            <span class="status-label">{label}</span>
            <p>{@render prose(finding.text)}</p>
            {#if finding.limits.length}<p class="finding-limit">
                <strong>Limit:</strong>
                {@render prose(finding.limits)}
              </p>{/if}
            {#if finding.would_help.length}<p class="finding-limit">
                <strong>Would help:</strong>
                {@render prose(finding.would_help)}
              </p>{/if}
            {@render sources(
              [...finding.text, ...finding.limits, ...finding.would_help],
              finding.evidence,
            )}
          </li>
        {/each}
      </ul>
    </section>
  {/if}
  {#if answer.next_steps.length || (answer.rule_template && onrule)}
    <section class="answer-section" aria-label="Next steps">
      <h3>Next steps</h3>
      {#if answer.next_steps.length}<ul>
          {#each answer.next_steps as step, index (index)}<li>
              {@render prose(step)}
            </li>{/each}
        </ul>{/if}
      {#if answer.rule_template && onrule}
        <Button
          onclick={() =>
            onrule(answer.rule_template ?? "", answer.rule_node_id ?? null)}
        >
          Draft a rule
        </Button>
        <p class="metadata">
          Opens an unsaved draft in the rule builder. Nothing runs until you
          review, save, and enable it.
        </p>
      {/if}
    </section>
  {/if}
  {@render children()}
</Advanced>
