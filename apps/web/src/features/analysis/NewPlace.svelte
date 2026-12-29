<script lang="ts">
  import { onMount, tick } from "svelte";
  import { isUnauthorized } from "../../shared/api";
  import { focusInvalidControl } from "../../shared/form-validation";
  import { liveUnits } from "../../shared/unit-choice";
  import { wholeDistance } from "../../shared/units";
  import {
    type Town,
    weatherApi,
    type WeatherState,
  } from "../../shared/weather-api";
  import Button from "../../ui/Button.svelte";
  import ChoiceGroup from "../../ui/ChoiceGroup.svelte";
  import Field from "../../ui/Field.svelte";
  import {
    coordinate,
    distinctLabels,
    freeName,
    placeText,
    type RadioPlace,
    radioPlaces,
    townText,
  } from "./places";
  import type { SettingsChange } from "./settings-change.svelte";
  import TownSearch from "./TownSearch.svelte";

  let {
    weather,
    canObserve,
    change,
    onclose,
    onexpired,
  }: {
    /** Unset while the settings are read, or when they could not be read. */
    weather: WeatherState | null;
    canObserve: boolean;
    change: SettingsChange<WeatherState>;
    onclose: () => void;
    onexpired: () => void;
  } = $props();

  const TOWN = "town";
  const COORDINATES = "coordinates";
  const WAIT = 10_000;

  /** Unset while the radios are read. */
  let radios = $state.raw<readonly RadioPlace[] | null>(null);
  let unread = $state(false);
  /** What the person chose. Until then, the first way is chosen already. */
  let chosen = $state<string | null>(null);
  let town = $state.raw<Town | null>(null);
  let latitude = $state("");
  let longitude = $state("");
  /** The name that the person typed, in place of the suggested one. */
  let typed = $state<string | null>(null);
  let problems = $state<{
    name?: string;
    latitude?: string;
    longitude?: string;
  }>({});
  let form = $state<HTMLFormElement>();
  const reading = new AbortController();

  const way = $derived(chosen ?? radios?.[0]?.id ?? TOWN);
  const radio = $derived(radios?.find((item) => item.id === way));
  const radioLabels = $derived(
    distinctLabels(
      (radios ?? []).map(({ name, place }) => ({
        label: `Where my radio is: ${name}`,
        place,
      })),
    ),
  );
  const place = $derived.by(() => {
    if (radio) return radio.place;
    if (way === TOWN) return town?.place ?? null;
    const at = {
      latitude: coordinate(latitude, 90),
      longitude: coordinate(longitude, 180),
    };
    return at.latitude === null || at.longitude === null
      ? null
      : { latitude: at.latitude, longitude: at.longitude };
  });
  const suggested = $derived.by(() => {
    const names = radio
      ? [radio.name]
      : way === TOWN && town
        ? [town.name, townText(town)]
        : null;
    const taken = weather?.sites.map((item) => item.site.name) ?? [];
    return names ? freeName(names, taken) : "";
  });
  const name = $derived(typed ?? suggested);

  async function readRadios(): Promise<void> {
    try {
      const mesh = await weatherApi.radios(
        AbortSignal.any([reading.signal, AbortSignal.timeout(WAIT)]),
      );
      radios = radioPlaces(mesh);
    } catch (failure) {
      if (reading.signal.aborted) return;
      if (isUnauthorized(failure)) onexpired();
      radios = [];
      unread = true;
    }
  }
  onMount(() => {
    if (canObserve) void readRadios();
    else radios = [];
    return () => reading.abort();
  });

  async function add(): Promise<void> {
    const typedPlace = way === COORDINATES;
    problems = {
      ...(name.trim() ? {} : { name: "Enter a name for this place." }),
      ...(typedPlace && coordinate(latitude, 90) === null
        ? { latitude: "Enter a number from -90 to 90, such as 47.6." }
        : {}),
      ...(typedPlace && coordinate(longitude, 180) === null
        ? { longitude: "Enter a number from -180 to 180, such as -122.3." }
        : {}),
    };
    if (Object.keys(problems).length || !place) {
      await tick();
      focusInvalidControl(form);
      return;
    }
    const body = { name: name.trim(), ...place };
    const added = await change.run(
      "add",
      body,
      (key) => weatherApi.add(body, key),
      weather?.settings.enabled
        ? `Place added: ${body.name}.`
        : `Place added: ${body.name}. Now turn on Get the weather.`,
    );
    if (reading.signal.aborted) {
      if (!added) change.error = "";
      return;
    }
    if (added) onclose();
  }
</script>

<p>
  Radios use the weather of the nearest place within about
  {wholeDistance(20, liveUnits())}.
</p>
{#if radios === null}
  <p class="action-status" role="status">Looking for your radio…</p>
{:else}
  {#if unread}<p class="metadata">
      BunnyUI cannot read where your radio is. Choose another way, or reload the
      page.
    </p>{/if}
  <ChoiceGroup
    legend="Where is it?"
    options={[
      ...radios.map(({ id }, index) => ({
        value: id,
        label: radioLabels[index] ?? "",
      })),
      { value: TOWN, label: "A town or city" },
      { value: COORDINATES, label: "Coordinates" },
    ]}
    value={way}
    onchange={(value) => {
      chosen = value;
      // An empty name was no choice, so the suggested one returns.
      typed ||= null;
      problems = {};
      change.clear();
    }}
  />
  <!-- What a person looked up stays while they try another way. -->
  <div class="page-column" hidden={way !== TOWN}>
    <TownSearch
      bind:town
      demonstration={weather?.fixture_mode ?? false}
      {onexpired}
    />
  </div>
  <form
    class="page-column"
    novalidate
    bind:this={form}
    aria-label="New place"
    onsubmit={(event) => {
      event.preventDefault();
      void add();
    }}
  >
    {#if way === COORDINATES}
      <Field
        id="place-latitude"
        label="Latitude"
        bind:value={latitude}
        hint="Such as 47.6"
        error={problems.latitude ?? ""}
      />
      <Field
        id="place-longitude"
        label="Longitude"
        bind:value={longitude}
        hint="Such as -122.3"
        error={problems.longitude ?? ""}
      />
    {/if}
    {#if place || way === COORDINATES}
      <Field
        id="place-name"
        label="Name"
        maxlength={60}
        bind:value={() => name, (value) => (typed = value)}
        error={problems.name ?? ""}
      />
      <p class="metadata" role="status">
        {place
          ? `BunnyUI stores and sends only ${placeText(place)}.`
          : "BunnyUI rounds the place to one decimal before it stores or sends it."}
      </p>
    {/if}
    <p class="field-error" role="alert">{change.error}</p>
    <div class="actions">
      {#if place || way === COORDINATES}
        <Button
          type="submit"
          variant="primary"
          pending={change.working === "add"}
          disabled={Boolean(change.working)}
        >
          Add place
        </Button>
      {/if}
      <Button onclick={onclose} disabled={Boolean(change.working)}>
        Cancel
      </Button>
    </div>
  </form>
{/if}
