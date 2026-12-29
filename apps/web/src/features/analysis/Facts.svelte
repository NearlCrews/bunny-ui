<script lang="ts">
  import { onMount, tick } from "svelte";
  import {
    analysisApi,
    type AnalysisResult,
    type Calculation,
    type Subject,
  } from "../../shared/analysis-api";
  import {
    type AnalysisSession,
    type QuestionScope,
  } from "../../shared/analysis-session";
  import { errorMessage, isUnauthorized } from "../../shared/api";
  import { keepFocus } from "../../shared/focus";
  import { dateTime, localTimeZone, timeZones } from "../../shared/format";
  import { liveUnits } from "../../shared/unit-choice";
  import { wholeDistance } from "../../shared/units";
  import Button from "../../ui/Button.svelte";
  import ChoiceGroup from "../../ui/ChoiceGroup.svelte";
  import PickField from "../../ui/PickField.svelte";
  import Notice from "../../ui/Notice.svelte";
  import Coverage from "./Coverage.svelte";
  import EventItem from "./EventItem.svelte";
  import FactItem from "./FactItem.svelte";
  import Limits from "./Limits.svelte";
  import ScopeBar from "./ScopeBar.svelte";
  import SeriesChart from "./SeriesChart.svelte";
  import { factRows, periodCoverage } from "./evidence";
  import { charts } from "./series";
  import {
    exclusionCount,
    exclusionText,
    metricLabel,
    resultNames,
    subjectLabel,
  } from "./labels";
  import {
    calculationQuery,
    daysOf,
    emptyView,
    narrowed,
    period,
    scopeOf,
  } from "./scope";

  let {
    session = $bindable(),
    onnavigate,
    onreveal,
    onexpired,
  }: {
    session: AnalysisSession;
    onnavigate: (event: MouseEvent, path: string) => void;
    onreveal: (subject: Subject) => string;
    onexpired: () => void;
  } = $props();

  const CHOICES: Array<{ value: Calculation; label: string; hint: string }> = [
    {
      value: "snapshot",
      label: "Summary",
      hint: "Counts and the coverage of each connection",
    },
    {
      value: "comparison",
      label: "Comparison",
      hint: "This period and the equal period before it",
    },
    {
      value: "changes",
      label: "Changes",
      hint: "Radios and links that appeared or went missing, and other events",
    },
    {
      value: "links",
      label: "One link",
      hint: "Both directions between two radios. First choose the link on the map",
    },
    {
      value: "patterns",
      label: "Patterns",
      hint: "Typical packets for each hour. Needs at least 4 days, or 28 for a week",
    },
    {
      value: "weather",
      label: "Weather",
      hint: "Stored weather near your radios. Needs a place and the weather turned on",
    },
  ];
  const PAGE = 30;
  const uid = $props.id();

  let choice = $state<Calculation>("comparison");
  let cycle = $state<"day" | "week">("day");
  let timeZone = $state(localTimeZone());
  let result = $state.raw<AnalysisResult | null>(null);
  /** The calculation of the result, because the form can already show another one. */
  let calculated = $state<Calculation>("comparison");
  let linkIgnored = $state(false);
  let working = $state(false);
  let error = $state("");
  let revealed = $state("");
  let shown = $state(PAGE);
  let controller: AbortController | undefined;
  let heading = $state<HTMLHeadingElement>();
  let factList = $state<HTMLUListElement>();

  const scope = $derived(session.scope ?? scopeOf(emptyView()));
  const names = $derived(result ? resultNames(result) : (): string => "");
  const rows = $derived(factRows(result?.facts ?? [], result?.baseline));
  const missingLink = $derived(choice === "links" && !scope.view.link);
  /** Only two calculations use both ends of a link. */
  const ignoresLink = (name: Calculation, about: QuestionScope): boolean =>
    about.view.link !== null && name !== "links" && name !== "weather";
  const neededDays = $derived(cycle === "week" ? 28 : 4);

  onMount(() => () => controller?.abort());

  async function calculate(
    name: Calculation,
    about: QuestionScope,
  ): Promise<void> {
    controller?.abort();
    const { signal } = (controller = new AbortController());
    working = true;
    error = revealed = "";
    try {
      const { now } = await analysisApi.availability(signal);
      const query = calculationQuery(about, now);
      if (name === "patterns") {
        query.set("cycle", cycle);
        query.set("time_zone", timeZone.trim() || "UTC");
      }
      const { link } = about.view;
      if (link && (name === "links" || name === "weather")) {
        query.set("transmitter", link.transmitter.id);
        query.set("receiver", link.receiver.id);
      }
      const next = await analysisApi.calculate(name, query, signal);
      if (signal.aborted) return;
      result = next;
      calculated = name;
      linkIgnored = ignoresLink(name, about);
      shown = PAGE;
      await tick();
      heading?.focus();
    } catch (failure) {
      if (signal.aborted) return;
      if (isUnauthorized(failure)) onexpired();
      else error = errorMessage(failure);
    } finally {
      if (!signal.aborted) working = false;
    }
  }

  function openLink(subject: Subject): void {
    const next = narrowed(scope, subject, names);
    session.scope = next;
    choice = "links";
    void calculate("links", next);
  }

  /** The button disappears with the last page, so the reader continues at its first new row. */
  function showMore(): void {
    const first = shown;
    void keepFocus(() => {
      shown += PAGE;
    }, [() => factList?.querySelectorAll<HTMLElement>(":scope > li")[first]]);
  }
</script>

{#snippet linkNote()}<p class="metadata">
    This calculation does not use the link. It covers every radio that the
    filters allow.
  </p>{/snippet}

<div class="page-heading">
  <div>
    <h1 id="page-heading" tabindex="-1">Calculated facts</h1>
    <p class="lede">
      BunnyUI calculates these from its own records. No AI is used, and nothing
      leaves BunnyUI.
    </p>
  </div>
  <div class="actions">
    <a
      class="ui-button"
      href="/analysis"
      onclick={(event) => onnavigate(event, "/analysis")}
    >
      Ask a question
    </a>
  </div>
</div>

<div class="facts-page page-parts">
  <form
    class="panel facts-form"
    aria-label="Calculation"
    onsubmit={(event) => {
      event.preventDefault();
      if (!missingLink)
        void keepFocus(() => calculate(choice, scope), [() => heading]);
    }}
  >
    <ChoiceGroup
      legend="Calculation"
      options={CHOICES}
      value={choice}
      onchange={(next) => (choice = next)}
    />
    <ScopeBar
      bind:scope={() => scope, (next) => (session.scope = next)}
      disabled={working}
    />
    {#if ignoresLink(choice, scope)}{@render linkNote()}{/if}
    {#if choice === "patterns"}
      <ChoiceGroup
        legend="Repeats every"
        options={[
          { value: "day", label: "Day" },
          { value: "week", label: "Week" },
        ]}
        value={cycle}
        onchange={(next) => (cycle = next)}
      />
      <PickField
        id={`${uid}-zone`}
        label="Time zone"
        bind:value={timeZone}
        options={timeZones().map((zone) => [zone, zone] as const)}
        hint="Daylight saving time moves the hours of a day."
      />
      {#if daysOf(scope) < neededDays}<Notice title="Choose a longer period">
          {cycle === "week"
            ? "A weekly pattern needs the same hour in at least four weeks."
            : "A daily pattern needs the same hour on at least four days."}
        </Notice>{/if}
    {/if}
    {#if missingLink}
      <Notice title="Choose a link first">
        Open a link on the map, then choose Ask AI about this. Or use Link
        history beside a link in a comparison.
      </Notice>
    {/if}
    <Button
      type="submit"
      variant="primary"
      pending={working}
      disabled={missingLink}
    >
      {working ? "Calculating…" : "Calculate"}
    </Button>
    <p class="field-error" role="alert">{error}</p>
  </form>

  <section class="facts-result" aria-label="Result">
    <p class="action-status" role="status">{revealed}</p>
    {#if !result}
      <p class="metadata">Choose a calculation to see its facts here.</p>
    {:else}
      <div>
        <h2 tabindex="-1" bind:this={heading}>
          {CHOICES.find((item) => item.value === calculated)?.label ?? "Result"}
        </h2>
        <p class="metadata">
          {period(result.window)}{result.baseline
            ? `, compared with ${period(result.baseline)}`
            : ""}
        </p>
        {#if linkIgnored}{@render linkNote()}{/if}
        <p class="metadata">
          Records up to {dateTime(result.cutoff)}. Method version {result.method_version}.
        </p>
        {#if result.fixture_mode}<p class="metadata">
            These records are fictional, not your mesh.
          </p>{/if}
      </div>
      {#each charts(result.series ?? []) as chart (chart[0]?.id)}<SeriesChart
          series={chart}
          events={result.events}
          {names}
          units={liveUnits()}
        />{/each}
      {#if rows.length}
        <section aria-label="Facts">
          <h3>Facts ({rows.length.toLocaleString()})</h3>
          <ul class="analysis-rows" bind:this={factList}>
            {#each rows.slice(0, shown) as { fact, parents, earlier } (fact.id)}
              {const label = $derived(
                `${metricLabel(fact.metric)}, ${subjectLabel(fact.subject, names)}`,
              )}
              <li tabindex="-1">
                <FactItem
                  {fact}
                  {parents}
                  {earlier}
                  asked={result.window}
                  {names}
                  units={liveUnits()}
                >
                  {#snippet actions()}
                    {#if fact.subject.node_id || fact.subject.transmitter}
                      <div class="evidence-actions">
                        <Button
                          variant="quiet"
                          aria-label={`Show on the map: ${label}`}
                          onclick={() => {
                            revealed = onreveal(fact.subject);
                          }}
                        >
                          Show on the map
                        </Button>
                        {#if fact.subject.transmitter && calculated !== "links"}<Button
                            variant="quiet"
                            aria-label={`Link history: ${subjectLabel(fact.subject, names)}`}
                            onclick={() => openLink(fact.subject)}
                          >
                            Link history
                          </Button>{/if}
                      </div>
                    {/if}
                  {/snippet}
                </FactItem>
              </li>
            {/each}
          </ul>
          {#if rows.length > shown}<Button onclick={showMore}>
              Show more facts
            </Button>{/if}
        </section>
      {/if}
      {#if result.events?.length}
        <section aria-label="Recorded events">
          <h3>Recorded events</h3>
          <ol class="analysis-rows">
            {#each result.events as event (event.id)}<li>
                <EventItem {event} {names} units={liveUnits()} />
              </li>{/each}
          </ol>
        </section>
      {/if}
      {#if !rows.length && !result.events?.length && !result.series?.length}
        <div class="empty-state">
          <h3>No facts for these radios and this period</h3>
          <p>
            {#if result.tool === "get_weather_context"}
              No stored weather belongs to these radios and this period. Weather
              needs a place within about {wholeDistance(20, liveUnits())} of a radio,
              and it must be on.
            {:else}
              BunnyUI has no records that this calculation can use. Choose a
              longer period or more radios. The coverage below shows when each
              connection collected.
            {/if}
          </p>
        </div>
      {/if}
      {#if result.exclusions?.length}
        <details>
          <summary>
            Not calculated ({exclusionCount(result)})
          </summary>
          <ul class="analysis-rows">
            {#each result.exclusions as item, index (index)}
              <li>
                <p>
                  {item.metric ? `${metricLabel(item.metric)}, ` : ""}<bdi>
                    {subjectLabel(item.subject, names)}
                  </bdi>
                </p>
                <p class="metadata">{exclusionText(item.reason)}</p>
              </li>
            {/each}
          </ul>
        </details>
      {/if}
      <Limits
        shown={Infinity}
        notes={result.limitation_notes ?? []}
        attributions={result.attributions ?? []}
      />
      {#each periodCoverage( [result] ) as { window, coverage } (window.since)}<Coverage
          {window}
          {coverage}
          {names}
        />{/each}
    {/if}
  </section>
</div>
