<script lang="ts">
  import { onDestroy, tick } from "svelte";
  import { errorMessage, isUnauthorized } from "../../shared/api";
  import { elementById, keepFocus } from "../../shared/focus";
  import { focusInvalidControl } from "../../shared/form-validation";
  import { dateTime } from "../../shared/format";
  import { onRefreshRequested } from "../../shared/pending-refresh";
  import { liveUnits } from "../../shared/unit-choice";
  import Button from "../../ui/Button.svelte";
  import ChoiceGroup from "../../ui/ChoiceGroup.svelte";
  import Notice from "../../ui/Notice.svelte";
  import TableRegion from "../../ui/TableRegion.svelte";
  import { storageApi } from "./api";
  import type {
    SummaryBucket,
    SummaryFamily,
    SummaryGrain,
    SummaryPage,
    SummaryQueryParams,
  } from "./contracts";
  import {
    bucketCompletenessLabel,
    bucketStateLabel,
    DEFAULT_PAGE_LIMIT,
    defaultRange,
    dimensionLabel,
    familyUsesScope,
    formatDimensionValue,
    formatMeasureValue,
    isBucketUncertainOrIncomplete,
    measureLabel,
    measureNote,
    mergeSummaryBuckets,
    rangeFields,
    rangeLabel,
    readRange,
    SUMMARY_FAMILIES,
    summaryFamilyDescription,
    summaryFamilyLabel,
  } from "./format";
  import RangeFields from "./RangeFields.svelte";

  let {
    onexpired,
    shown = $bindable(),
  }: {
    onexpired: () => void;
    /** The query of the rows on the screen. A failed one does not replace it. */
    shown: SummaryQueryParams | null;
  } = $props();

  const uid = $props.id();
  const heading = [elementById("history-heading")];
  const first = defaultRange();

  let family = $state<SummaryFamily>("receptions");
  let grain = $state<SummaryGrain>("daily");
  let from = $state(rangeFields(first, "daily").from);
  let to = $state(rangeFields(first, "daily").to);
  let fromError = $state("");
  let toError = $state("");
  let form = $state<HTMLFormElement>();

  let asked = queryFor(first);
  let page = $state.raw<SummaryPage | null>(null);
  let loading = $state(false);
  let error = $state("");
  let moreError = $state("");
  let expired = false;
  let controller: AbortController | null = null;

  const dimensions = $derived(page?.dimensions ?? []);
  const measures = $derived(page?.measures ?? []);
  const items = $derived(page?.items ?? []);
  const buckets = $derived(page?.buckets ?? []);
  const states = $derived(
    new Map(buckets.map((bucket) => [bucket.since, bucket])),
  );
  const uncertain = $derived(buckets.some(isBucketUncertainOrIncomplete));

  function queryFor(range: {
    since: string;
    until: string;
  }): SummaryQueryParams {
    return {
      family,
      grain,
      ...range,
      ...(familyUsesScope(family) ? { scope: "all" as const } : {}),
      limit: DEFAULT_PAGE_LIMIT,
    };
  }

  function stateText(bucket: SummaryBucket): string {
    return `${bucketStateLabel(bucket)}, ${bucketCompletenessLabel(bucket.completeness).toLowerCase()}`;
  }

  /** Reads a new range, or the next rows of the one on the screen. */
  async function load(more = false): Promise<void> {
    const query = more && shown ? shown : asked;
    const page_cursor = more ? (page?.next_cursor ?? undefined) : undefined;
    if (more && !page_cursor) return;
    controller?.abort();
    const own = new AbortController();
    controller = own;
    loading = true;
    moreError = "";
    if (!more) error = "";
    try {
      const next = await storageApi.summary(
        { ...query, page_cursor },
        own.signal,
      );
      if (own.signal.aborted) return;
      page =
        more && page
          ? {
              ...next,
              items: [...(page.items ?? []), ...(next.items ?? [])],
              buckets: mergeSummaryBuckets(
                page.buckets ?? [],
                next.buckets ?? [],
              ),
              changed_since_start:
                page.changed_since_start || next.changed_since_start,
            }
          : next;
      shown = query;
    } catch (failure) {
      if (own.signal.aborted) return;
      expired = isUnauthorized(failure);
      if (expired) onexpired();
      if (more) moreError = errorMessage(failure);
      else error = errorMessage(failure);
    } finally {
      if (controller === own) loading = false;
    }
  }

  async function submit(): Promise<void> {
    const checked = readRange(from, to, grain);
    ({ fromError, toError } = checked);
    if (!checked.range) {
      await tick();
      focusInvalidControl(form);
      return;
    }
    asked = queryFor(checked.range);
    await load();
  }

  function setGrain(next: SummaryGrain): void {
    const range = readRange(from, to, grain).range ?? defaultRange();
    grain = next;
    ({ from, to } = rangeFields(range, next));
  }

  void load();

  const stopRefreshRequests = onRefreshRequested(() => {
    if (expired) moreError = "";
    expired = false;
    if (!page || error) void keepFocus(() => load(), heading);
  });

  onDestroy(() => {
    controller?.abort();
    stopRefreshRequests();
    shown = null;
  });
</script>

<section
  class="page-column"
  aria-labelledby="history-heading"
  aria-busy={loading}
  data-testid="history-statistics"
>
  <h2 id="history-heading" tabindex="-1">History</h2>
  <p class="metadata">
    Totals for each day or hour. They stay after single reports are deleted.
  </p>
  <form
    class="page-column"
    novalidate
    bind:this={form}
    oninput={() => {
      fromError = toError = "";
    }}
    onsubmit={(event) => {
      event.preventDefault();
      void keepFocus(submit, heading);
    }}
  >
    <div class="page-column">
      <div class="ui-field">
        <label for={`${uid}-family`}>What</label>
        <select
          id={`${uid}-family`}
          aria-describedby={`${uid}-family-hint`}
          bind:value={family}
        >
          {#each SUMMARY_FAMILIES as option (option)}
            <option value={option}>{summaryFamilyLabel(option)}</option>
          {/each}
        </select>
        <p class="field-hint" id={`${uid}-family-hint`}>
          {summaryFamilyDescription(family)}
        </p>
      </div>
      <ChoiceGroup
        legend="For each"
        options={[
          { value: "daily", label: "Day" },
          { value: "hourly", label: "Hour" },
        ]}
        value={grain}
        onchange={setGrain}
      />
      <RangeFields id={uid} {grain} bind:from bind:to {fromError} {toError} />
    </div>
    <div class="actions">
      <Button type="submit" pending={loading}>Show</Button>
    </div>
  </form>

  {#if error}<Notice title="The history could not be read" tone="error">
      <p role="alert">{error}</p>
      <div class="actions">
        <Button
          onclick={() => void keepFocus(() => load(), heading)}
          disabled={loading}
        >
          Try again
        </Button>
      </div>
    </Notice>{/if}

  {#if page}
    <h3 id={`${uid}-rows`} tabindex="-1">
      {summaryFamilyLabel(page.family)}, {rangeLabel(page.range, page.grain)}
    </h3>
    {#if page.changed_since_start}<p class="metadata">
        New data arrived while these rows were read. Show them again to get rows
        that fit together.
      </p>{/if}
    {#if uncertain}<p class="metadata" data-testid="history-uncertain">
        BunnyUI did not hear everything, or has not finished counting. Few or no
        rows do not mean that the mesh was quiet.
      </p>{/if}
    {#if page.linked_identities?.length}<p class="metadata">
        {#each page.linked_identities as linked (linked.selected_node_id)}
          <code>{linked.selected_node_id}</code> stands for {linked.members
            .length} linked identities. Each row keeps its own.
        {/each}
      </p>{/if}
    {#if items.length}
      <TableRegion label="History">
        <table aria-describedby={`${uid}-unknown`}>
          <thead>
            <tr>
              <th scope="col">From</th>
              {#each dimensions as name (name)}<th scope="col">
                  {dimensionLabel(name)}
                </th>{/each}
              {#each measures as measure (measure.name)}
                {const note = $derived(measureNote(measure))}
                <th
                  scope="col"
                  class={{
                    numeric: !["bins", "attribute"].includes(
                      measure.combination,
                    ),
                  }}
                >
                  {measureLabel(measure)}
                  {#if note}<span class="metadata">{note}</span>{/if}
                </th>
              {/each}
            </tr>
          </thead>
          <tbody>
            {#each items as item, index (index)}
              {const bucket = $derived(states.get(item.bucket_start))}
              <tr>
                <td>
                  {dateTime(item.bucket_start)}
                  {#if bucket && isBucketUncertainOrIncomplete(bucket)}<span
                      class="metadata"
                    >
                      {stateText(bucket)}
                    </span>{/if}
                </td>
                {#each dimensions as name (name)}
                  {const value = $derived(
                    formatDimensionValue(name, item.dimensions[name]),
                  )}
                  <td>
                    <bdi>{value.label}</bdi>
                    {#if value.canonical && value.canonical !== value.label}<code
                        class="metadata"
                      >
                        <bdi>{value.canonical}</bdi>
                      </code>{/if}
                  </td>
                {/each}
                {#each measures as measure (measure.name)}
                  {const cell = $derived(
                    formatMeasureValue(measure, item, liveUnits()),
                  )}
                  <td class={{ numeric: cell.numeric }}>
                    {cell.primary}
                    {#if cell.detail}<span class="metadata">
                        {cell.detail}
                      </span>{/if}
                  </td>
                {/each}
              </tr>
            {/each}
          </tbody>
        </table>
      </TableRegion>
      <p class="metadata" id={`${uid}-unknown`}>
        “Unknown” means not reported. It is not zero.
      </p>
    {:else}<p data-testid="history-empty">
        {buckets.length
          ? "Nothing was counted in this time."
          : "BunnyUI has no totals for this time yet."}
      </p>{/if}
    {#if moreError}<p class="field-error" role="alert">{moreError}</p>{/if}
    {#if page.next_cursor}<div class="actions">
        <Button
          pending={loading}
          onclick={() =>
            void keepFocus(
              () => load(true),
              [elementById(`${uid}-rows`), ...heading],
            )}
        >
          Show more rows
        </Button>
      </div>{/if}
    {#if buckets.length}
      <h3>How complete each time is</h3>
      <TableRegion label="How complete each time is">
        <table>
          <thead>
            <tr>
              <th scope="col">From</th>
              <th scope="col">Totals</th>
              <th scope="col">Heard</th>
              <th scope="col">Counted</th>
              <th scope="col">Final since</th>
              <th scope="col" class="numeric">Late changes</th>
            </tr>
          </thead>
          <tbody>
            {#each buckets as bucket (bucket.since)}<tr>
                <td>{dateTime(bucket.since)}</td>
                <td>{bucketStateLabel(bucket)}</td>
                <td>{bucketCompletenessLabel(bucket.completeness)}</td>
                <td>
                  {bucket.computed_at
                    ? dateTime(bucket.computed_at)
                    : "Not yet"}
                </td>
                <td>
                  {bucket.finalized_at
                    ? dateTime(bucket.finalized_at)
                    : "Not yet"}
                </td>
                <td class="numeric">{bucket.late_changes}</td>
              </tr>{/each}
          </tbody>
        </table>
      </TableRegion>
      <p class="metadata">
        Counted with version {page.interpretation_version} of the rules.
      </p>
    {/if}
  {:else if !error}<p class="action-status" role="status">
      Loading the history…
    </p>{/if}
</section>
