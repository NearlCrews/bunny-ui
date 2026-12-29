<script lang="ts">
  import { onMount } from "svelte";
  import { errorMessage } from "../../shared/api";
  import { isPlainClick } from "../../shared/navigation";
  import {
    type FoundRadio,
    type RadioAddressInput,
    radioSetupApi,
  } from "../../shared/radio-setup-api";
  import Advanced from "../../ui/Advanced.svelte";
  import LinkRow from "../../ui/LinkRow.svelte";
  import { ADD, radioTitle, type Way, WAYS } from "./words";

  let {
    begin,
    radios,
    onnavigate,
  }: {
    begin: (address: RadioAddressInput) => Promise<void>;
    /** How many radios the map has. */
    radios: number;
    onnavigate: (event: MouseEvent, href: string) => void;
  } = $props();

  let usb = $state.raw<FoundRadio[]>([]);
  let starting = $state(false);
  /** The radio that the row named when the press began. */
  let named: FoundRadio | undefined;
  let error = $state("");

  const only = $derived(usb.length === 1 ? usb[0] : undefined);
  const usbDetail = $derived(
    only
      ? `${radioTitle(only)} is plugged in`
      : usb.length
        ? `${usb.length} radios are plugged in`
        : WAYS.usb.detail,
  );

  onMount(() => {
    const controller = new AbortController();
    // Reading the names of USB ports disturbs nothing. The other ways ask first.
    radioSetupApi.search("serial", controller.signal).then(
      ({ radios = [] }) => {
        usb = radios.filter((radio) => !radio.source_id);
      },
      () => undefined,
    );
    return () => controller.abort();
  });

  /** The row names the one radio, so a press on it is the choice of that radio. */
  async function open(event: MouseEvent, href: string): Promise<void> {
    if (
      !only ||
      named !== only ||
      href !== `${ADD}/usb` ||
      !isPlainClick(event)
    ) {
      onnavigate(event, href);
      return;
    }
    event.preventDefault();
    if (starting) return;
    starting = true;
    error = "";
    try {
      await begin({ transport: only.transport, endpoint: only.endpoint });
    } catch (failure: unknown) {
      error = errorMessage(failure);
    } finally {
      starting = false;
    }
  }

  function press(): void {
    named = only;
  }
</script>

<svelte:window onpointerdowncapture={press} onkeydowncapture={press} />

<div class="page-column connection-step">
  <h1 id="page-heading" tabindex="-1">What do you want to connect?</h1>

  <ul class="link-rows" aria-label="Ways to connect">
    {#each Object.entries(WAYS) as [way, words] (way)}
      <LinkRow
        title={words.title}
        detail={(way as Way) === "usb" ? usbDetail : words.detail}
        href={`${ADD}/${way}`}
        onnavigate={open}
      />
    {/each}
    <LinkRow
      title="Public MQTT server"
      detail="No radio needed. Adds radios that report to it"
      href={`${ADD}/internet`}
      onnavigate={open}
    />
  </ul>
  <p class={{ "sr-only": !starting }} role="status">
    {starting && only
      ? `Checking ${radioTitle(only)}…`
      : usb.length
        ? usbDetail
        : ""}
  </p>
  {#if radios && !starting}<p class="metadata">
      Reachable only by radio? See All radios.
    </p>{/if}
  <p class="field-error" role="alert">{error}</p>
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
</div>
