<script lang="ts">
  import { onDestroy, tick } from "svelte";
  import {
    analysisApi,
    type Payload,
    type RunView,
    type Subject,
  } from "../../shared/analysis-api";
  import { errorMessage } from "../../shared/api";
  import { keepFocus } from "../../shared/focus";
  import { dateTime, formatDuration, pluralize } from "../../shared/format";
  import Advanced from "../../ui/Advanced.svelte";
  import Button from "../../ui/Button.svelte";
  import Notice from "../../ui/Notice.svelte";
  import Answer from "./Answer.svelte";
  import Coverage from "./Coverage.svelte";
  import EvidenceList from "./EvidenceList.svelte";
  import Limits from "./Limits.svelte";
  import PayloadText from "./PayloadText.svelte";
  import SeriesChart from "./SeriesChart.svelte";
  import { periodCoverage, runEvents, runSeries } from "./evidence";
  import { charts } from "./series";
  import {
    endedText,
    isActive,
    money,
    type Names,
    requestLabel,
    SCRIPTED,
    sentOnly,
    sentText,
    stageText,
  } from "./labels";
  import { askedAbout, period } from "./scope";

  let {
    run,
    names,
    scripted = false,
    oncancel,
    onreveal,
    onrule,
  }: {
    run: RunView;
    names: Names;
    /** The demonstration answers without a model. */
    scripted?: boolean;
    oncancel: (run: RunView) => Promise<void>;
    onreveal?: (subject: Subject) => string;
    onrule?: (template: string, nodeId: string | null) => void;
  } = $props();

  const uid = $props.id();
  const itemId = (name: string): string => `${uid}-${name}`;
  const active = $derived(isActive(run));
  const series = $derived(runSeries(run));
  let canceling = $state(false);
  let payloads = $state.raw<Payload[] | null>(null);
  let payloadError = $state("");
  let loadingPayloads = $state(false);
  let payloadRead: AbortController | undefined;
  /** Where the reader was when a citation moved the focus. */
  let origin: HTMLElement | null = null;
  /** Without an answer, the facts are the result. */
  let opened = $state<boolean | null>(null);
  let heading = $state<HTMLHeadingElement>();
  let sent = $state<HTMLElement>();

  async function cite(name: string, from: HTMLElement): Promise<void> {
    origin = from;
    opened = true;
    await tick();
    const item = document.getElementById(itemId(name));
    item?.closest("details")?.setAttribute("open", "");
    item?.focus();
    item?.scrollIntoView({ block: "nearest" });
  }

  function back(): void {
    const target = origin?.isConnected ? origin : heading;
    target?.focus();
  }

  async function loadPayloads(): Promise<void> {
    if (payloads || loadingPayloads) return;
    const { signal } = (payloadRead = new AbortController());
    loadingPayloads = true;
    payloadError = "";
    try {
      const found = await analysisApi.payloads(run.id, signal);
      if (!signal.aborted) payloads = sentOnly(found);
    } catch (failure) {
      if (!signal.aborted) payloadError = errorMessage(failure);
    } finally {
      if (!signal.aborted) loadingPayloads = false;
    }
  }
  onDestroy(() => payloadRead?.abort());
</script>

{#snippet facts()}
  <p class="metadata">
    <bdi>{askedAbout(run.scope, names)}</bdi>, {period(run.scope.window)}.
    Records up to {dateTime(run.scope.cutoff)}.
  </p>
  {#each charts(series) as chart (chart[0]?.id)}<SeriesChart
      series={chart}
      events={runEvents(run)}
      {names}
    />{/each}
  <Limits notes={run.limitations} attributions={run.attributions} />
  {#if run.evidence.length}
    <EvidenceList {run} {names} {itemId} onback={back} {onreveal} />
    {#each periodCoverage(run.results) as { window, coverage } (`${window.since} ${window.until}`)}<Coverage
        {window}
        {coverage}
        {names}
      />{/each}
  {/if}
  <section bind:this={sent} aria-labelledby={`${uid}-sent`}>
    <h3 id={`${uid}-sent`}>Model, cost, and data sent</h3>
    <dl class="analysis-facts">
      <div>
        <dt>Model</dt>
        <dd>{scripted ? SCRIPTED : run.model_name}</dd>
      </div>
      <div>
        <dt>Cost</dt>
        <dd>
          {money(run.cost)}
          <span class="metadata">{sentText(run.turns)}</span>
        </dd>
      </div>
      {#if run.removed}<div>
          <dt>Removed from your question</dt>
          <dd>
            {pluralize(run.removed, "value")} that the model must not see
          </dd>
        </div>{/if}
      <div>
        <dt>Finished</dt>
        <dd>{dateTime(run.finished_at ?? null)}</dd>
      </div>
    </dl>
    {#if payloads}
      {#each payloads as payload (payload.number)}<PayloadText
          {payload}
          label={requestLabel(payload)}
        />{/each}
    {:else if sentOnly(run.turns).length}
      <Button
        pending={loadingPayloads}
        onclick={() =>
          void keepFocus(loadPayloads, [
            () => sent?.querySelector<HTMLElement>(".payload-text"),
          ])}
      >
        {loadingPayloads ? "Loading the data…" : "Show the data that was sent"}
      </Button>
    {/if}
    <p class="field-error" role="alert">{payloadError}</p>
  </section>
{/snippet}

<article class="run" aria-labelledby={`${uid}-question`}>
  <h2 id={`${uid}-question`} tabindex="-1" bind:this={heading}>
    {run.question}
  </h2>
  {#if active}
    <div class="run-progress">
      <p>
        <strong>{stageText(run)}</strong>
        {#if run.elapsed !== null}<span class="metadata">
            {formatDuration(run.elapsed)}
          </span>{/if}
      </p>
      <Button
        pending={canceling}
        onclick={async () => {
          canceling = true;
          await oncancel(run);
          canceling = false;
        }}
      >
        {canceling ? "Canceling…" : "Cancel question"}
      </Button>
    </div>
  {:else if run.answer}
    <Answer
      answer={run.answer}
      evidence={run.evidence}
      {names}
      {scripted}
      bind:open={() => opened ?? false, (open) => (opened = open)}
      oncite={(name, from) => void cite(name, from)}
      {onrule}
      children={facts}
    />
  {:else}
    <Notice
      title={run.state === "canceled" ? "Question canceled" : "No answer"}
    >
      <p>{endedText(run.code ?? run.state)}</p>
      {#if run.problems.length}<details>
          <summary>What the check found</summary>
          <ul>
            {#each run.problems as problem (problem)}<li>{problem}</li>{/each}
          </ul>
        </details>{/if}
    </Notice>
    <Advanced
      label="The calculated facts"
      bind:open={() => opened ?? true, (open) => (opened = open)}
    >
      {@render facts()}
    </Advanced>
  {/if}
</article>
