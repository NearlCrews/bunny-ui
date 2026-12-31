<script lang="ts">
  import { liveUnits } from "../shared/unit-choice";
  import Button from "../ui/Button.svelte";
  import Icon from "../ui/Icon.svelte";
  import type { Grouping } from "./contracts";
  import {
    distanceInWords,
    GROUP_DEFAULT_PX,
    GROUP_MAX_PX,
    GROUP_MIN_PX,
  } from "./grouping";

  let {
    open = $bindable(false),
    pixels,
    grouping,
    onchange,
  }: {
    open?: boolean;
    /** The size on the screen that the person chose. */
    pixels: number;
    grouping: Grouping | null;
    onchange: (pixels: number) => void;
  } = $props();
  const id = $props.id();
  let summary: HTMLElement;

  const distance = $derived(
    grouping ? distanceInWords(grouping.meters, liveUnits().miles) : "",
  );
  const result = $derived(
    !grouping?.groups
      ? "Makes no groups here."
      : `Makes ${grouping.groups} ${grouping.groups === 1 ? "group" : "groups"}.`,
  );
</script>

<details class="renderer-group" data-floating-layer bind:open>
  <summary
    bind:this={summary}
    aria-label="Group radios"
    data-tip="Adjust how nearby radios are grouped"
  >
    <Icon name="group" />
  </summary>
  <div class="renderer-popover">
    <div>
      <div class="renderer-group-label">
        <label for={id}>Group radios within</label>
        <output for={id}>{distance}</output>
      </div>
      <input
        {id}
        type="range"
        min={GROUP_MIN_PX}
        max={GROUP_MAX_PX}
        step="4"
        value={pixels}
        aria-valuetext={distance}
        aria-describedby={`${id}-result`}
        oninput={(event) => onchange(event.currentTarget.valueAsNumber)}
      />
      <p id={`${id}-result`} class="metadata">
        {result} Zoom in, and the distance gets shorter.
      </p>
      <div class="renderer-group-actions">
        <Button variant="quiet" onclick={() => onchange(GROUP_DEFAULT_PX)}>
          Reset
        </Button>
        <Button
          variant="quiet"
          onclick={() => {
            open = false;
            summary.focus();
          }}
        >
          Done
        </Button>
      </div>
    </div>
  </div>
</details>
