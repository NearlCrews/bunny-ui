<script lang="ts">
  import { onMount } from "svelte";
  import { errorMessage } from "../../shared/api";
  import {
    type FoundRadio,
    type RadioAddressInput,
    radioSetupApi,
  } from "../../shared/radio-setup-api";
  import { restoreFocusToHeading } from "../../shared/focus";
  import Advanced from "../../ui/Advanced.svelte";
  import Button from "../../ui/Button.svelte";
  import LinkRow from "../../ui/LinkRow.svelte";
  import {
    ADD,
    addressOf,
    lookAlike,
    radioDetail,
    radioTitle,
    WAYS,
  } from "./words";

  let {
    begin,
    radios,
    onnavigate,
  }: {
    begin: (address: RadioAddressInput, sure?: boolean) => Promise<void>;
    /** How many radios the map has. */
    radios: number;
    onnavigate: (event: MouseEvent, href: string) => void;
  } = $props();

  /** The radios to pick from. A later answer only adds below, so no row moves. */
  let found = $state.raw<FoundRadio[]>([]);
  let searching = $state(true);
  /** The searches that worked and found nothing new. */
  let empty = $state.raw<string[]>([]);
  /** The person wants none of the radios that were found. */
  let others = $state(false);
  let pending = $state("");
  let error = $state("");

  const same = $derived(lookAlike(found));

  onMount(() => {
    const controller = new AbortController();
    // A search reads names and asks the home network. It opens no radio.
    void (async () => {
      for (const transport of ["serial", "tcp"] as const) {
        const result = await radioSetupApi
          .search(transport, controller.signal)
          .catch(() => null);
        if (controller.signal.aborted) return;
        const fresh = (result?.radios ?? []).filter((item) => !item.source_id);
        found = [...found, ...fresh];
        if (result?.state === "ready" && !fresh.length)
          empty = [...empty, transport];
      }
      searching = false;
    })();
    return () => controller.abort();
  });

  function showOthers(): Promise<void> {
    others = true;
    // The button that had the focus is gone.
    return restoreFocusToHeading();
  }

  /** A new radio on a cable is known by its place. The others name themselves first. */
  async function connect(radio: FoundRadio): Promise<void> {
    if (pending) return;
    pending = radio.endpoint;
    error = "";
    try {
      await begin(
        addressOf(radio),
        radio.transport === "serial" && !radio.source_name && !same,
      );
    } catch (failure: unknown) {
      error = errorMessage(failure);
    } finally {
      pending = "";
    }
  }
</script>

<div class="page-column connection-step">
  <h1 id="page-heading" tabindex="-1">What do you want to connect?</h1>

  {#if found.length && !others}
    <p>
      Pick only a Meshtastic radio. Another device, such as a 3D printer, can
      restart. Other apps can then use the radio only through BunnyUI.
    </p>
    <ul class="link-rows" aria-label="Radios">
      {#each found as radio (`${radio.endpoint}|${radio.port}`)}
        <li>
          <button
            type="button"
            class="link-row"
            aria-busy={pending === radio.endpoint || undefined}
            onclick={() => void connect(radio)}
          >
            <strong>Connect <bdi>{radioTitle(radio)}</bdi></strong>
            <span class="metadata">{radioDetail(radio)}</span>
          </button>
        </li>
      {/each}
    </ul>
  {/if}
  <p class="field-error" role="alert">{error}</p>
  <p class={{ "sr-only": !searching }} role="status">
    {searching
      ? "Looking for radios…"
      : found.length
        ? `BunnyUI found ${found.length}.`
        : empty.length
          ? "No radio found."
          : ""}
  </p>
  {#if !searching && found.length && !others}
    <Button onclick={() => void showOthers()}>Connect something else</Button>
  {:else if !searching}
    <ul class="link-rows" aria-label="Ways to connect">
      {#each Object.entries(WAYS) as [way, words] (way)}
        <LinkRow
          title={words.title}
          detail={(empty.includes(words.transport) && words.none) ||
            words.detail}
          href={`${ADD}/${way}`}
          {onnavigate}
        />
      {/each}
      <LinkRow
        title="Public MQTT server"
        detail="No radio needed. Adds radios that report to it"
        href={`${ADD}/internet`}
        {onnavigate}
      />
    </ul>
    {#if radios}<p class="metadata">
        Reachable only by radio? See All radios.
      </p>{/if}
    <Advanced label="Advanced: MeshCore and other setups">
      <ul class="link-rows">
        <LinkRow
          title="Set up by hand"
          detail="Any address, MeshCore radios, and your own MQTT server"
          href="/sources/settings"
          {onnavigate}
        />
      </ul>
    </Advanced>
  {/if}
</div>
