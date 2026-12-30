<script lang="ts">
  import { tick } from "svelte";
  import { focusInvalidControl } from "../../shared/form-validation";
  import { dateTime } from "../../shared/format";
  import MeshFilterFields from "./MeshFilterFields.svelte";
  import Button from "../../ui/Button.svelte";
  import { HEARD_HOURS, heardWords } from "./heard-within";
  import type { MeshState } from "./mesh-state.svelte";

  let { mesh, lines }: { mesh: MeshState; lines: boolean } = $props();
  const id = $props.id();
  let form = $state<HTMLFormElement>();
  /** The slider ends with every radio, whenever it was heard. */
  const steps = [...HEARD_HOURS, 0];
  const step = $derived(steps.indexOf(Number(mesh.heard)));
  /** Where the slider is while a person moves it. */
  let moving = $state<number | null>(null);
  const heard = $derived(heardWords(steps[moving ?? step] ?? 0));
  $effect(() => {
    void mesh.heard;
    void mesh.paused;
    moving = null;
  });

  function apply(event: SubmitEvent): void {
    event.preventDefault();
    if (!mesh.applyFilters()) void tick().then(() => focusInvalidControl(form));
  }
</script>

<div class="ui-field">
  <label for={`${id}-heard`}>Show radios heard in: {heard}</label>
  <input
    id={`${id}-heard`}
    type="range"
    min="0"
    max={steps.length - 1}
    value={step}
    aria-valuetext={heard}
    disabled={mesh.paused}
    oninput={(event) => (moving = event.currentTarget.valueAsNumber)}
    onchange={(event) => {
      moving = null;
      mesh.showHeard(String(steps[event.currentTarget.valueAsNumber] || ""));
    }}
  />
</div>
{#if lines}<label class="mesh-check">
    <input type="checkbox" bind:checked={mesh.showAllLinks} />Show every line
  </label>
  <p class="field-hint">
    A big mesh shows only the lines of your radio and the one that you open.
  </p>{/if}
<form
  class="mesh-filter-form"
  data-text="kept"
  aria-label="Mesh filters"
  bind:this={form}
  onsubmit={apply}
>
  <p class="field-hint">
    Filters apply to the map, the lists of radios and links, and Traffic.
  </p>
  <div class="mesh-filter-grid">
    {#if mesh.data}<MeshFilterFields
        bind:filters={mesh.draft}
        data={mesh.data}
        error={mesh.filterError}
        errorId={`${id}-range-error`}
      />{/if}
  </div>
  <p class="field-error" id={`${id}-range-error`} role="status">
    {mesh.filterError}
  </p>
  {#if mesh.paused}<p class="metadata">
      Resume live updates before you change the filters.
    </p>{/if}
  <div class="actions">
    <Button type="submit" variant="primary" disabled={mesh.paused}>
      Apply filters
    </Button>
    <Button onclick={mesh.clearFilters} disabled={mesh.paused}>
      Clear filters
    </Button>
  </div>
</form>
{#if mesh.data}<p class="metadata mesh-window-label">
    {dateTime(mesh.data.range.since)} to {dateTime(mesh.data.range.until)}
  </p>{/if}
