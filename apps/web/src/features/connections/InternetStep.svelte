<script lang="ts">
  import { onMount, tick, untrack } from "svelte";
  import { errorMessage } from "../../shared/api";
  import { keepFocus, pageHeading } from "../../shared/focus";
  import {
    radioSetupApi,
    type WatchInputWritable,
  } from "../../shared/radio-setup-api";
  import { type MqttSource, sourcesApi } from "../../shared/sources-api";
  import Button from "../../ui/Button.svelte";
  import AreaField from "./AreaField.svelte";
  import { MeshChoice } from "./mesh-choice.svelte";
  import MeshField from "./MeshField.svelte";
  import {
    areaOf,
    likelyRegion,
    PUBLIC_SERVER,
    REGIONS,
    type Region,
    regionOf,
  } from "./regions";
  import { ADD, BY_HAND } from "./words";

  let {
    sourceId,
    onvisit,
  }: {
    /** An earlier attempt whose answers change. */
    sourceId: string | null;
    onvisit: (path: string) => void;
  } = $props();

  let region = $state(
    likelyRegion(Intl.DateTimeFormat().resolvedOptions().timeZone),
  );
  let area = $state<string | null>(untrack(() => unanswered(region)));
  let form: HTMLFormElement | undefined;
  let earlier = $state.raw<MqttSource | null>(null);
  const mesh = new MeshChoice();
  /** Without the earlier answers, the same form would add a second connection. */
  let ready = $state(false);
  let left = false;
  let pending = $state(false);
  let error = $state("");
  let stateError = $state("");
  let areaError = $state("");
  /** A repeated request with the same answers must not add a second connection. */
  let request: { body: string; key: string } | null = null;

  /** A state has to be chosen. Elsewhere, no area is an answer too. */
  function unanswered(chosen: Region): string | null {
    return chosen === "US" ? null : "";
  }

  async function load(): Promise<void> {
    error = "";
    try {
      const found = sourceId
        ? (await sourcesApi.sources()).find(({ id }) => id === sourceId)
        : undefined;
      await mesh.load(found?.settings.network_id);
      if (left) return;
      // Its answers are on another page.
      if (found && found.settings.hostname !== PUBLIC_SERVER) {
        onvisit(`${BY_HAND}/${found.id}`);
        return;
      }
      if (found) fill(found);
      ready = true;
    } catch (failure: unknown) {
      if (!left) error = errorMessage(failure);
    }
  }

  function fill(found: MqttSource): void {
    earlier = found;
    const { topics } = found.settings;
    const known = regionOf(topics);
    if (!known) return;
    region = known;
    area = areaOf(topics);
  }

  onMount(() => {
    void load();
    return () => {
      left = true;
    };
  });

  function answers(): WatchInputWritable {
    return {
      region,
      // Only spaces are not an answer. Without them, the whole region would follow.
      ...(area ? { area: area.trim() || area } : {}),
      ...mesh.chosen,
      ...(earlier
        ? { replaces: { source_id: earlier.id, revision: earlier.revision } }
        : {}),
    };
  }

  function editArea(value: string | null): void {
    area = value;
    stateError = areaError = "";
  }

  async function watch(event: SubmitEvent): Promise<void> {
    event.preventDefault();
    if (pending || !ready) return;
    error = "";
    stateError = area === null ? "Choose a state or area." : "";
    const missingArea =
      form?.querySelector<HTMLInputElement>("#mesh-area:invalid");
    areaError = missingArea ? "Enter the area to listen to." : "";
    if (stateError || areaError) {
      await tick();
      if (!left)
        form?.querySelector<HTMLElement>('[aria-invalid="true"]')?.focus();
      return;
    }
    pending = true;
    const body = answers();
    const text = JSON.stringify(body);
    if (request?.body !== text)
      request = { body: text, key: crypto.randomUUID() };
    try {
      const { source_id } = await radioSetupApi.watch(body, request.key);
      if (!left) onvisit(`${ADD}/${source_id}`);
    } catch (failure: unknown) {
      if (left) return;
      error = errorMessage(failure);
      pending = false;
    }
  }
</script>

<div class="page-column connection-step">
  <h1 id="page-heading" tabindex="-1">Listen to the public MQTT server</h1>
  <p>
    Radios of your area that report there appear on your map, with their names,
    positions, and LongFast messages. BunnyUI only listens.
  </p>
  <form class="step-form" novalidate bind:this={form} onsubmit={watch}>
    <div class="ui-field">
      <label for="mesh-region">Region</label><select
        id="mesh-region"
        bind:value={
          () => region,
          (chosen) => {
            region = chosen;
            editArea(unanswered(chosen));
          }
        }
      >
        {#each REGIONS as [id, label] (id)}<option value={id}>
            {label}
          </option>{/each}
      </select>
    </div>
    {#key region}<AreaField
        {region}
        bind:area={() => area, editArea}
        {stateError}
        {areaError}
      />{/key}
    <MeshField choice={mesh} />
    <p class="field-error" role="alert">{error}</p>
    <div class="actions">
      {#if error && !ready}
        <Button
          variant="primary"
          onclick={() => void keepFocus(load, [pageHeading])}
        >
          Try again
        </Button>
      {:else}
        <Button type="submit" variant="primary" pending={pending || !ready}>
          Start listening
        </Button>
      {/if}
    </div>
  </form>
</div>
