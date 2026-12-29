<script lang="ts">
  import Button from "../ui/Button.svelte";
  import Icon from "../ui/Icon.svelte";
  import {
    DEFAULT_TRAFFIC_VISIBILITY,
    type TrafficVisibility,
  } from "./traffic-visibility";

  let {
    open = $bindable(false),
    value,
    onchange,
  }: {
    open?: boolean;
    value: TrafficVisibility;
    onchange: (next: TrafficVisibility) => void;
  } = $props();
  let summary: HTMLElement;
</script>

<details class="renderer-traffic" data-floating-layer bind:open>
  <summary
    bind:this={summary}
    aria-label="Show traffic lines"
    data-tip="Choose which traffic lines to show"
  >
    <Icon name="lines" />
  </summary>
  {#if open}<div class="renderer-popover">
      <fieldset class="renderer-traffic-group">
        <legend>Traffic lines</legend>
        <label class="ui-switch">
          <span>Radio lines</span>
          <input
            type="checkbox"
            role="switch"
            checked={value.radio}
            onchange={(event) =>
              onchange({ ...value, radio: event.currentTarget.checked })}
          />
        </label>
        <label class="ui-switch">
          <span>MQTT lines</span>
          <input
            type="checkbox"
            role="switch"
            checked={value.mqtt}
            onchange={(event) =>
              onchange({ ...value, mqtt: event.currentTarget.checked })}
          />
        </label>
      </fieldset>
      {#if !value.radio && !value.mqtt}
        <p class="metadata">All lines hidden. Radios stay on the map.</p>
      {/if}
      <div class="renderer-group-actions">
        <Button
          variant="quiet"
          onclick={() => onchange({ ...DEFAULT_TRAFFIC_VISIBILITY })}
        >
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
    </div>{/if}
</details>
