<script lang="ts">
  import { onMount, untrack } from "svelte";
  import { analysisApi, type SettingsView } from "../../shared/analysis-api";
  import { errorMessage, isUnauthorized } from "../../shared/api";
  import { keepFocus, pageHeading } from "../../shared/focus";
  import { onRefreshRequested } from "../../shared/pending-refresh";
  import { weatherApi, type WeatherState } from "../../shared/weather-api";
  import Advanced from "../../ui/Advanced.svelte";
  import Button from "../../ui/Button.svelte";
  import Notice from "../../ui/Notice.svelte";
  import KeyDetails from "./KeyDetails.svelte";
  import ModelSettings from "./ModelSettings.svelte";
  import NewPlace from "./NewPlace.svelte";
  import QuestionSettings from "./QuestionSettings.svelte";
  import { SettingsChange } from "./settings-change.svelte";
  import WeatherSettings from "./WeatherSettings.svelte";
  import WhatIsSent from "./WhatIsSent.svelte";

  let {
    adding,
    canObserve,
    onnavigate,
    onvisit,
    onexpired,
  }: {
    /** The page that adds a place, instead of the settings. */
    adding: boolean;
    /** Without it, the places of the own radios cannot be read. */
    canObserve: boolean;
    onnavigate: (event: MouseEvent, path: string) => void;
    onvisit: (path: string) => void;
    onexpired: () => void;
  } = $props();

  // The connector checks a new key within a few seconds.
  const CHECK_INTERVAL = 3000;
  const MAX_CHECKS = 20;
  let provider = $state.raw<SettingsView | null>(null);
  let weather = $state.raw<WeatherState | null>(null);
  let error = $state("");
  let controller: AbortController | undefined;
  let checks = $state(0);
  const checking = $derived(provider?.settings.key?.state === "unchecked");
  const unanswered = $derived(checking && checks >= MAX_CHECKS);

  async function load(): Promise<void> {
    controller?.abort();
    const { signal } = (controller = new AbortController());
    try {
      const [settings, places] = await Promise.all([
        analysisApi.provider(signal),
        weatherApi.state(signal),
      ]);
      if (signal.aborted) return;
      provider = settings;
      weather = places;
      error = "";
    } catch (failure) {
      if (signal.aborted) return;
      if (isUnauthorized(failure)) onexpired();
      else error = errorMessage(failure);
    }
  }

  onMount(() => {
    void load();
    const stop = onRefreshRequested(() => void load());
    return () => {
      stop();
      controller?.abort();
    };
  });
  $effect(() => {
    if (!checking || checks >= MAX_CHECKS) return;
    const timer = setTimeout(async () => {
      await load();
      checks += 1;
    }, CHECK_INTERVAL);
    return () => clearTimeout(timer);
  });

  /** A read that started before a change has the older state, so its answer must not win. */
  function changed(): void {
    controller?.abort();
    checks = 0;
  }
  function providerChanged(next?: SettingsView): void {
    changed();
    if (next) provider = next;
    else void load();
  }
  const weatherChange = new SettingsChange<WeatherState>(
    (next) => {
      changed();
      if (next) weather = next;
      else void load();
    },
    () => onexpired(),
    pageHeading,
  );
  async function reload(): Promise<void> {
    checks = 0;
    await load();
  }
  // The result of an earlier change does not belong to a new place.
  let wasAdding = false;
  $effect(() => {
    if (adding) untrack(() => weatherChange.clear());
    else if (wasAdding) weatherChange.error = "";
    wasAdding = adding;
  });
</script>

<div class="page-parts page-column">
  <h1 id="page-heading" tabindex="-1">
    {adding ? "Add a place" : "AI and weather"}
  </h1>
  {#if adding}<NewPlace
      {weather}
      {canObserve}
      change={weatherChange}
      onclose={() => onvisit("/settings/analysis")}
      {onexpired}
    />{/if}
  <!-- What a person typed stays while they add a place. -->
  <div
    class="page-column"
    data-text="lost"
    data-held="/settings/analysis"
    hidden={adding}
  >
    {#if error}<Notice title="The settings could not be read" tone="error">
        <p role="alert">{error}</p>
      </Notice>{/if}
    {#if unanswered}<Notice title="The key is still not checked">
        The part of BunnyUI that connects to OpenRouter may have stopped.
      </Notice>{/if}
    {#if error || unanswered}<div class="actions">
        <Button onclick={() => void keepFocus(reload, [pageHeading])}>
          Try again
        </Button>
      </div>{/if}
    {#if provider && weather}
      {#if provider.fixture_mode || weather.fixture_mode}<p class="metadata">
          A demonstration. Nothing leaves BunnyUI.
        </p>{/if}
      <QuestionSettings
        view={provider}
        onchanged={providerChanged}
        {onexpired}
      />
      <WeatherSettings state={weather} change={weatherChange} {onnavigate} />
      <Advanced label="Model, limits, and privacy">
        <ModelSettings
          view={provider}
          onchanged={providerChanged}
          {onexpired}
        />
        <KeyDetails view={provider} onchanged={providerChanged} {onexpired} />
        <WhatIsSent
          sites={weather.sites}
          keepsData={provider.settings.key?.retention_enforced === false}
        />
      </Advanced>
    {:else if !error}
      <p class="action-status" role="status">Loading settings…</p>
    {/if}
  </div>
</div>
