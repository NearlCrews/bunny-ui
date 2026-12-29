<script lang="ts">
  import { onDestroy, tick, untrack } from "svelte";
  import {
    errorMessage,
    isUnauthorized,
    MutationKey,
  } from "../../../shared/api";
  import {
    type FocusTarget,
    pageHeading,
    restoreLostFocus,
  } from "../../../shared/focus";
  import { focusInvalidControl } from "../../../shared/form-validation";
  import { dateTime } from "../../../shared/format";
  import { positionOriginLabel } from "../../../shared/record-labels";
  import { MAX_LATITUDE } from "../../../rendering/scene";
  import {
    nodeApi,
    type PositionOverrideInput,
  } from "../../../shared/node-api";
  import { liveUnits } from "../../../shared/unit-choice";
  import { measured } from "../../../shared/units";
  import Advanced from "../../../ui/Advanced.svelte";
  import Button from "../../../ui/Button.svelte";
  import FactGrid from "../../../ui/FactGrid.svelte";
  import FactRows from "../../../ui/FactRows.svelte";
  import { freshnessLabel, positionExactness } from "../labels";
  import {
    overrideProjectsIntoView,
    type PendingPosition,
    positionConfirmed,
    positionReason,
  } from "../position-confirmation";
  import { whenWords } from "../radio-words";
  import { viewBlock } from "../review-actions";
  import type { WorkspaceNode } from "../types";
  import type { RadioToolProps } from "./tools";

  type Position = NonNullable<WorkspaceNode["position"]>;

  let {
    mesh,
    data,
    node,
    frozen,
    canManage,
    onrefresh,
    onexpired,
  }: RadioToolProps = $props();

  const id = $props.id();
  let latitude = $state<number | null | undefined>(
    untrack(() => node.position?.latitude),
  );
  let longitude = $state<number | null | undefined>(
    untrack(() => node.position?.longitude),
  );
  let saving = $state(false);
  let pending = $state<PendingPosition | null>(null);
  /** A change that took longer than the page waits. It can still arrive. */
  let late = $state<PendingPosition | null>(null);
  let status = $state("");
  let error = $state("");
  let advanced = $state(false);
  let form = $state<HTMLFormElement>();
  /** What is wrong with each field after a person pressed the button. */
  let wrong = $state({ latitude: "", longitude: "" });
  let timer: ReturnType<typeof setTimeout> | undefined;
  /** The button that a person pressed. It can disappear with the change. */
  let pressed: Element | null = null;
  const controller = new AbortController();
  const mutation = new MutationKey();
  const position = $derived(node.position);
  const byHand = $derived(position?.origin === "operator_override");
  const blocked = $derived(
    viewBlock(mesh.paused, mesh.outside, "move this radio"),
  );
  const unavailable = $derived(blocked !== "" || saving || pending !== null);

  onDestroy(() => {
    clearTimeout(timer);
    controller.abort();
  });

  const coordinates = (item: Position): string =>
    `${item.latitude.toFixed(5)}, ${item.longitude.toFixed(5)}`;
  const facts = $derived(
    position
      ? [
          {
            name: "Known since",
            value:
              position.freshness === "unknown"
                ? "Unknown"
                : whenWords(position.observed_at, data.reference_time, frozen),
            title: dateTime(position.observed_at),
          },
          {
            name: "How exact",
            value: positionExactness(position, liveUnits()),
          },
          { name: "Coordinates", value: coordinates(position) },
        ]
      : [],
  );
  const exact = (item: Position): [string, string][] => [
    ["Coordinates", coordinates(item)],
    ["Recorded", dateTime(item.observed_at)],
    [
      "Age",
      item.freshness === "unknown" ? "Unknown" : freshnessLabel(item.freshness),
    ],
    ["Origin", positionOriginLabel(item.origin)],
    [
      "Exactness",
      item.precision_m === null
        ? "Unknown"
        : (measured(item.precision_m, "m", liveUnits()) ?? "Unknown"),
    ],
    [
      "Precision",
      item.precision_bits == null ? "Unknown" : `${item.precision_bits} bits`,
    ],
  ];

  async function settle(
    text: string,
    unconfirmed: PendingPosition | null = null,
  ): Promise<void> {
    clearTimeout(timer);
    late = unconfirmed;
    pending = null;
    status = text;
    await tick();
    const button: FocusTarget = () => pressed as HTMLElement | null;
    restoreLostFocus([button, pageHeading]);
  }

  $effect(() => {
    const change = pending ?? late;
    if (!change || !positionConfirmed(change, node, data.cursor)) return;
    const removed = change.desired === null;
    untrack(
      () =>
        void settle(
          removed
            ? "The place that was set by hand is removed."
            : "The radio is moved.",
        ),
    );
  });

  /** The coordinates of the form, or null after it said what is wrong. */
  function wanted(): PositionOverrideInput | null {
    const outside = (value: number | null | undefined, limit: number) =>
      !(value != null && Math.abs(value) <= limit);
    wrong = {
      latitude: outside(latitude, MAX_LATITUDE)
        ? `Enter a latitude from -${MAX_LATITUDE} to ${MAX_LATITUDE}. The map ends there.`
        : latitude === 0 && longitude === 0
          ? "Enter another place. The pair 0, 0 means no position."
          : "",
      longitude: outside(longitude, 180)
        ? "Enter a longitude from -180 to 180."
        : "",
    };
    return wrong.latitude ||
      wrong.longitude ||
      latitude == null ||
      longitude == null
      ? null
      : { latitude, longitude };
  }

  // A place that was pressed on the map needs no second answer.
  $effect(() => {
    const { wanted } = mesh;
    if (wanted?.id !== node.id || !form || (unavailable && !blocked)) return;
    untrack(() => {
      mesh.wanted = null;
      if (blocked) return;
      ({ latitude, longitude } = wanted.place);
      form?.requestSubmit();
    });
  });

  async function submit(remove: boolean): Promise<void> {
    if (unavailable) return;
    error = "";
    status = "";
    late = null;
    const desired = remove ? null : wanted();
    if (!remove && !desired) {
      await tick();
      focusInvalidControl(form);
      return;
    }
    if (remove) wrong = { latitude: "", longitude: "" };
    pressed = document.activeElement;
    const baselineCursor = data.cursor;
    const appears = overrideProjectsIntoView({
      fixture: data.fixture,
      explicitRange: mesh.explicitRange,
      range: data.range,
    });
    const key = mutation.forBody(
      desired
        ? { action: "set", id: node.id, ...desired }
        : { action: "clear", id: node.id },
    );
    saving = true;
    try {
      if (desired)
        await nodeApi.setPosition(node.id, desired, key, controller.signal);
      else await nodeApi.clearPosition(node.id, key, controller.signal);
      if (controller.signal.aborted) return;
      mutation.reset();
      if (appears) {
        pending = { desired, baselineCursor };
        status = "Saving…";
        timer = setTimeout(() => {
          void settle(
            "BunnyUI could not confirm the change yet. Check the place before you try again.",
            pending,
          );
          onrefresh();
        }, 12_000);
      } else
        status =
          "Saved for today's map. This page shows an earlier time, so nothing changes here.";
      onrefresh();
    } catch (failure) {
      if (controller.signal.aborted) return;
      if (isUnauthorized(failure)) onexpired();
      else error = errorMessage(failure);
    } finally {
      if (!controller.signal.aborted) {
        saving = false;
        if (!pending) void settle(status);
      }
    }
  }
</script>

{#snippet coordinate(
  name: "latitude" | "longitude",
  label: string,
  get: () => number | null | undefined,
  set: (value: number | null | undefined) => void,
)}
  <div class="ui-field">
    <label for={`${id}-${name}`}>{label}</label>
    <input
      id={`${id}-${name}`}
      {name}
      type="number"
      step="any"
      required
      disabled={unavailable}
      aria-invalid={wrong[name] ? "true" : undefined}
      aria-describedby={wrong[name] ? `${id}-${name}-error` : undefined}
      bind:value={get, set}
    />
    {#if wrong[name]}<p class="field-error" id={`${id}-${name}-error`}>
        {wrong[name]}
      </p>{/if}
  </div>
{/snippet}

<p>{positionReason(node.position_selection_reason)}</p>
{#if facts.length}<FactRows {facts} />{/if}
{#if canManage}
  <form
    bind:this={form}
    novalidate
    class="page-parts page-column"
    onsubmit={(event) => {
      event.preventDefault();
      void submit(false);
    }}
  >
    <h2>{position ? "Put it somewhere else" : "Put it on the map"}</h2>
    <p>Press the map where it is, or enter the coordinates.</p>
    <p class="metadata">
      This moves it on the map of everyone who uses this BunnyUI. The radio
      keeps its own position.
    </p>
    <div class="place-fields">
      {@render coordinate(
        "latitude",
        "Latitude",
        () => latitude,
        (value) => (latitude = value),
      )}
      {@render coordinate(
        "longitude",
        "Longitude",
        () => longitude,
        (value) => (longitude = value),
      )}
    </div>
    <div class="actions">
      <Button
        type="submit"
        variant="primary"
        pending={saving}
        disabled={unavailable}
      >
        Put it here
      </Button>
      {#if byHand}<Button
          onclick={() => void submit(true)}
          disabled={unavailable}
        >
          {node.latest_position_report
            ? "Use the position from the radio"
            : "Take it off the map"}
        </Button>{/if}
    </div>
    {#if blocked}<p class="metadata">{blocked}</p>{/if}
  </form>
{:else}
  <p class="metadata">Only an administrator can move a radio on the map.</p>
{/if}
<p class="field-error" role="alert">{error}</p>
<p class="action-status" role="status">{status}</p>
<Advanced label="Reported positions" bind:open={advanced}>
  {#if advanced}
    {#if node.latest_position_report}
      <section>
        <h2>The newest report</h2>
        <FactGrid facts={exact(node.latest_position_report)} />
      </section>
    {/if}
    <section>
      <h2>Reports in this period</h2>
      {#each node.position_history as item, index (`${item.observed_at}:${index}`)}
        <FactGrid facts={exact(item)} />
      {:else}
        <p class="metadata">The radio did not report a position.</p>
      {/each}
    </section>
  {/if}
</Advanced>
