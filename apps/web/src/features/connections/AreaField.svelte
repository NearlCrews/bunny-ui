<script lang="ts">
  import Field from "../../ui/Field.svelte";
  import { type Region, STATES } from "./regions";

  let {
    region,
    area = $bindable(),
    stateError,
    areaError,
  }: {
    region: Region;
    /** Empty for the whole region. Null means that the person has not chosen yet. */
    area: string | null;
    stateError: string;
    areaError: string;
  } = $props();

  const WHOLE = "whole";
  const OTHER = "other";
  let typed = $state(false);
  const choice = $derived.by(() => {
    if (typed) return OTHER;
    if (area === null) return "";
    if (!area) return WHOLE;
    return STATES.some(([code]) => code === area) ? area : OTHER;
  });

  function choose(value: string): void {
    typed = value === OTHER;
    area = typed || value === WHOLE ? "" : value;
  }
</script>

{#if region === "US"}
  <div class="ui-field">
    <label for="mesh-state">State</label><select
      id="mesh-state"
      required
      aria-invalid={stateError ? "true" : undefined}
      aria-describedby={stateError
        ? "mesh-state-hint mesh-state-error"
        : "mesh-state-hint"}
      bind:value={() => choice, choose}
    >
      <option value="" disabled>Choose a state</option>
      {#each STATES as [code, name] (code)}<option value={code}>
          {name}
        </option>{/each}
      <option value={OTHER}>Another area, or a part of Canada</option>
      <option value={WHOLE}>The whole region, with a lot of radios</option>
    </select>
    <p class="field-hint" id="mesh-state-hint">
      You see only the radios that share on MQTT for this state.
    </p>
    {#if stateError}<p class="field-error" id="mesh-state-error">
        {stateError}
      </p>{/if}
  </div>
{/if}
{#if region !== "US" || choice === OTHER}
  <Field
    id="mesh-area"
    label="Area"
    hint={region === "US"
      ? "What the radios there have after msh/US/ in their MQTT settings, such as bayarea."
      : "Often the country code, such as DE. Empty means the whole region."}
    required={region === "US"}
    error={areaError}
    maxlength={31}
    autocomplete="off"
    bind:value={
      () => area ?? "",
      (value) => {
        typed = true;
        area = value;
      }
    }
  />
{/if}
