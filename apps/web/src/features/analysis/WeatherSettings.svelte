<script lang="ts">
  import { tick } from "svelte";
  import { pageHeading } from "../../shared/focus";
  import { focusInvalidControl } from "../../shared/form-validation";
  import { shortTime } from "../../shared/format";
  import { liveUnits } from "../../shared/unit-choice";
  import { wholeDistance } from "../../shared/units";
  import {
    type SiteStatus,
    weatherApi,
    type WeatherState,
  } from "../../shared/weather-api";
  import Button from "../../ui/Button.svelte";
  import ConfirmDialog from "../../ui/ConfirmDialog.svelte";
  import Field from "../../ui/Field.svelte";
  import LinkButton from "../../ui/LinkButton.svelte";
  import Notice from "../../ui/Notice.svelte";
  import ChangeResult from "./ChangeResult.svelte";
  import { weatherText } from "./labels";
  import { placeText } from "./places";
  import type { SettingsChange } from "./settings-change.svelte";

  let {
    state: weather,
    change,
    onnavigate,
  }: {
    state: WeatherState;
    change: SettingsChange<WeatherState>;
    onnavigate: (event: MouseEvent, path: string) => void;
  } = $props();

  const uid = $props.id();
  let renaming = $state<string | null>(null);
  let name = $state("");
  let problem = $state("");
  let deleting = $state.raw<SiteStatus["site"] | null>(null);
  let form = $state<HTMLFormElement>();
  const working = $derived(Boolean(change.working));
  const enabled = $derived(weather.settings.enabled ?? false);

  function turn(on: boolean): void {
    const revision = weather.settings.revision ?? 0;
    void change.run(
      "enable",
      ["enable", on, revision],
      (key) => weatherApi.save(on, revision, key),
      on
        ? "Weather is on."
        : "Weather is off. BunnyUI keeps the stored values.",
    );
  }

  const renameButton = (id: string): string => `${uid}-rename-${id}`;
  async function openRename(site: SiteStatus["site"]): Promise<void> {
    change.clear();
    name = site.name;
    problem = "";
    renaming = site.id;
    await tick();
    document.getElementById(`${uid}-name`)?.focus();
  }
  async function closeRename(id: string): Promise<void> {
    renaming = null;
    await tick();
    document.getElementById(renameButton(id))?.focus();
  }
  async function rename(site: SiteStatus["site"]): Promise<void> {
    const next = name.trim();
    problem = next ? "" : "Enter a name for this place.";
    if (problem) {
      await tick();
      focusInvalidControl(form);
      return;
    }
    if (
      await change.run(
        "rename",
        [site.id, next, site.revision],
        (key) => weatherApi.rename(site.id, next, site.revision, key),
        "Place renamed.",
      )
    )
      await closeRename(site.id);
  }

  async function remove(): Promise<void> {
    if (!deleting) return;
    const { id } = deleting;
    if (
      await change.run(
        "delete",
        ["delete", id],
        (key) => weatherApi.remove(id, key),
        "Place and its weather deleted.",
      )
    )
      deleting = null;
  }
</script>

<section class="page-column" aria-labelledby={`${uid}-heading`}>
  <h2 id={`${uid}-heading`}>Weather</h2>
  <p>
    Compares changes with rain and wind. Open-Meteo gets your internet address
    and each place, rounded to about {wholeDistance(11, liveUnits())}.
  </p>
  {#if weather.sites.length || enabled}
    <label class="ui-switch">
      <strong>Get the weather</strong>
      <input
        type="checkbox"
        role="switch"
        checked={enabled}
        aria-busy={change.working === "enable" || undefined}
        onchange={({ currentTarget }) => {
          const on = currentTarget.checked;
          // The switch follows the server.
          currentTarget.checked = !on;
          turn(on);
        }}
      />
    </label>
  {/if}
  {#if weather.paused}<Notice title="Weather is paused">
      {weatherText(weather.paused)} BunnyUI continues when there is space.
    </Notice>{/if}
  {#if weather.sites.length}
    <ul class="link-rows" aria-label="Places">
      {#each weather.sites as { site, forecast_until } (site.id)}
        <li class="link-row link-row-static action-row">
          {#if renaming === site.id}
            <form
              class="page-column"
              novalidate
              bind:this={form}
              aria-label={`Rename ${site.name}`}
              onsubmit={(event) => {
                event.preventDefault();
                void rename(site);
              }}
            >
              <Field
                id={`${uid}-name`}
                label="New name"
                maxlength={60}
                bind:value={name}
                error={problem}
              />
              <div class="actions">
                <Button type="submit" pending={working}>Save name</Button>
                <Button
                  variant="quiet"
                  onclick={() => void closeRename(site.id)}
                >
                  Cancel
                </Button>
              </div>
            </form>
          {:else}
            <span>
              <strong><bdi>{site.name}</bdi></strong>
              <span class={site.code ? "field-error" : "metadata"}>
                {site.code
                  ? weatherText(site.code)
                  : forecast_until
                    ? `Near ${placeText(site.place)}. Forecast until ${shortTime(forecast_until, new Date(), true)}.`
                    : `Near ${placeText(site.place)}. No forecast yet.`}
              </span>
            </span>
            <span class="actions">
              <Button
                id={renameButton(site.id)}
                variant="quiet"
                onclick={() => void openRename(site)}
              >
                Rename <span class="sr-only">{site.name}</span>
              </Button>
              <Button
                variant="quiet"
                onclick={() => {
                  change.clear();
                  deleting = site;
                }}
              >
                Delete <span class="sr-only">{site.name}</span>
              </Button>
            </span>
          {/if}
        </li>
      {/each}
    </ul>
  {/if}
  <ChangeResult {change} />
  <div class="actions">
    <LinkButton href="/settings/analysis/new-place" {onnavigate}>
      Add a place
    </LinkButton>
  </div>
</section>

<ConfirmDialog
  open={deleting !== null}
  title={`Delete ${deleting?.name ?? "this place"}?`}
  description="The place and all weather that is stored for it are deleted. Earlier answers keep the values that they show."
  action="Delete place"
  pending={change.working === "delete"}
  pendingLabel="Deleting…"
  error={change.error}
  focusFallback={pageHeading}
  onconfirm={() => void remove()}
  oncancel={() => {
    change.clear();
    deleting = null;
  }}
/>
