<script lang="ts">
  import { onDestroy, tick, untrack } from "svelte";
  import {
    errorMessage,
    isPermissionDenied,
    isUnauthorized,
  } from "../../shared/api";
  import { elementById, keepFocus } from "../../shared/focus";
  import { focusInvalidControl } from "../../shared/form-validation";
  import { onRefreshRequested } from "../../shared/pending-refresh";
  import Button from "../../ui/Button.svelte";
  import ChoiceGroup from "../../ui/ChoiceGroup.svelte";
  import type {
    ExportFormat,
    ExportKind,
    ExportQueryParams,
    SummaryQueryParams,
  } from "./contracts";
  import { downloadExportPage, type ExportPageResult } from "./export";
  import {
    defaultRange,
    formatBytes,
    MAX_PAGE_LIMIT,
    rangeFields,
    rangeLabel,
    readRange,
    summaryFamilyLabel,
  } from "./format";
  import RangeFields from "./RangeFields.svelte";

  let {
    onexpired,
    ondenied,
    shown,
  }: {
    onexpired: () => void;
    ondenied: () => void;
    /** The history on the screen, which can be downloaded too. */
    shown: SummaryQueryParams | null;
  } = $props();

  /** The server exports single reports for at most this many days at once. */
  const MOST_DAYS = 31;
  const uid = $props.id();
  const heading = [elementById("storage-exports-heading")];
  const first = rangeFields(defaultRange(), "daily");

  let kind = $state<ExportKind>("nodes");
  let format = $state<ExportFormat>("csv");
  let from = $state(first.from);
  let to = $state(first.to);
  let fromError = $state("");
  let toError = $state("");
  let form = $state<HTMLFormElement>();

  let downloading = $state(false);
  let error = $state("");
  let result = $state.raw<ExportPageResult | null>(null);
  let asked: ExportQueryParams | null = null;
  let expired = false;
  let controller: AbortController | null = null;

  /**
   * Another choice ends the active download, so a late answer cannot save a
   * file or offer the next part of something else.
   */
  function restart(): void {
    controller?.abort();
    controller = null;
    downloading = false;
    result = null;
    asked = null;
    error = fromError = toError = "";
  }

  async function download(params: ExportQueryParams): Promise<void> {
    if (downloading) return;
    const own = new AbortController();
    controller = own;
    downloading = true;
    error = "";
    try {
      const next = await downloadExportPage(params, own.signal);
      if (own.signal.aborted) return;
      result = next;
      asked = params;
    } catch (failure) {
      if (own.signal.aborted) return;
      expired = isUnauthorized(failure);
      if (expired) onexpired();
      if (isPermissionDenied(failure)) ondenied();
      error = errorMessage(failure);
    } finally {
      if (controller === own) downloading = false;
    }
  }

  async function submit(): Promise<void> {
    if (kind === "summary") {
      if (shown)
        await download({ ...shown, kind, format, limit: MAX_PAGE_LIMIT });
      return;
    }
    if (kind === "nodes") {
      // The list of radios has no period, so nobody has to choose one.
      await download({
        kind,
        format,
        limit: MAX_PAGE_LIMIT,
        ...defaultRange(),
      });
      return;
    }
    const checked = readRange(from, to, "daily", MOST_DAYS);
    ({ fromError, toError } = checked);
    if (!checked.range) {
      await tick();
      focusInvalidControl(form);
      return;
    }
    await download({ kind, format, limit: MAX_PAGE_LIMIT, ...checked.range });
  }

  async function next(): Promise<void> {
    if (asked && result?.nextCursor)
      await download({ ...asked, page_cursor: result.nextCursor });
  }

  $effect(() => {
    const query = shown;
    untrack(() => {
      if (kind !== "summary") return;
      restart();
      if (!query) kind = "nodes";
    });
  });

  // A download starts again only when the person asks for it.
  const stopRefreshRequests = onRefreshRequested(() => {
    if (expired) error = "";
    expired = false;
  });

  onDestroy(() => {
    controller?.abort();
    stopRefreshRequests();
  });
</script>

<section
  class="page-column"
  aria-labelledby="storage-exports-heading"
  aria-busy={downloading}
  data-testid="storage-exports"
>
  <h2 id="storage-exports-heading" tabindex="-1">Download a copy</h2>
  <p class="metadata">
    A file never contains messages, places, raw packets, or keys. It has at most {MAX_PAGE_LIMIT}
    rows, so a long list comes in parts.
  </p>
  <form
    class="page-column"
    novalidate
    bind:this={form}
    oninput={restart}
    onsubmit={(event) => {
      event.preventDefault();
      void keepFocus(submit, heading);
    }}
  >
    <div class="page-column">
      <ChoiceGroup
        legend="What"
        options={[
          { value: "nodes", label: "All radios" },
          { value: "traffic", label: "Packets, up to 31 days at once" },
          ...(shown
            ? [
                {
                  value: "summary" as const,
                  label: `History: ${summaryFamilyLabel(shown.family)}, ${rangeLabel(shown, shown.grain)}`,
                },
              ]
            : []),
        ]}
        value={kind}
        onchange={(next) => (kind = next)}
      />
      <ChoiceGroup
        legend="File type"
        options={[
          { value: "csv", label: "For a spreadsheet (CSV)" },
          { value: "ndjson", label: "For a program (NDJSON)" },
        ]}
        value={format}
        onchange={(next) => (format = next)}
      />
      {#if kind === "traffic"}<RangeFields
          id={`${uid}-range`}
          grain="daily"
          bind:from
          bind:to
          {fromError}
          {toError}
        />{/if}
    </div>
    {#if error}<p class="field-error" role="alert">{error}</p>{/if}
    <div class="actions">
      <Button type="submit" pending={downloading}>Download</Button>
      {#if result?.nextCursor}<Button
          disabled={downloading}
          onclick={() => void keepFocus(next, heading)}
        >
          Download the next part
        </Button>{/if}
    </div>
  </form>
  <p class="action-status" role="status" data-testid="storage-export-result">
    {#if result}
      Saved {result.filename} ({formatBytes(result.bytes)}).
      {result.nextCursor ? "There are more rows." : "That was the last part."}
      {result.changedSinceStart
        ? "New data arrived in between. Start again if the parts must fit together."
        : ""}
    {/if}
  </p>
</section>
