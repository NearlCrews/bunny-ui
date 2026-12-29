<script lang="ts">
  import { onMount, tick } from "svelte";
  import { errorMessage } from "../../shared/api";
  import { restoreFocusToHeading } from "../../shared/focus";
  import {
    type FoundRadio,
    type RadioAddressInput,
    type RadioSearch,
    radioSetupApi,
  } from "../../shared/radio-setup-api";
  import Advanced from "../../ui/Advanced.svelte";
  import Button from "../../ui/Button.svelte";
  import PickField from "../../ui/PickField.svelte";
  import PortField from "./PortField.svelte";
  import { lookAlike, radioDetail, radioTitle, type Way, WAYS } from "./words";

  let {
    way,
    begin,
  }: { way: Way; begin: (address: RadioAddressInput) => Promise<void> } =
    $props();

  const words = $derived(WAYS[way]);
  let result = $state.raw<RadioSearch | null>(null);
  let error = $state("");
  let pending = $state("");
  let address = $state("");
  let addressInput = $state<HTMLInputElement>();
  let port = $state("4403");
  let portInput = $state<HTMLInputElement>();
  let invalidPort = $state(false);
  let addressError = $state("");
  let controller: AbortController | undefined;

  const radios = $derived(result?.radios ?? []);
  const title = $derived.by(() => {
    if (!result) return "Looking for radios";
    if (radios.length) return "Which radio?";
    if (result.state === "not_set_up") return `BunnyUI cannot look ${words.on}`;
    if (result.state === "unavailable") return "The search did not work";
    return `No radio found ${words.on}`;
  });
  // The step changes by itself. Its heading stays the same element and keeps the
  // focus, so a status says the change once in every screen reader.
  const said = $derived(
    radios.length
      ? `BunnyUI found ${radios.length} ${words.on}.`
      : result
        ? title
        : "",
  );

  async function search(): Promise<void> {
    controller?.abort();
    const current = (controller = new AbortController());
    result = null;
    error = "";
    try {
      result = await radioSetupApi.search(words.transport, current.signal);
    } catch (failure: unknown) {
      if (current.signal.aborted) return;
      error = errorMessage(failure);
      result = { transport: words.transport, state: "unavailable" };
    }
    // The button that had the focus is gone.
    await restoreFocusToHeading();
  }

  onMount(() => {
    void search();
    return () => controller?.abort();
  });

  async function pick(chosen: RadioAddressInput): Promise<void> {
    if (pending) return;
    pending = chosen.endpoint;
    error = "";
    try {
      await begin(chosen);
    } catch (failure: unknown) {
      error = errorMessage(failure);
    } finally {
      pending = "";
    }
  }

  const choose = ({ transport, endpoint, port }: FoundRadio): Promise<void> =>
    pick({ transport, endpoint, ...(transport === "tcp" ? { port } : {}) });

  async function useAddress(event: SubmitEvent): Promise<void> {
    event.preventDefault();
    addressError = address.trim() ? "" : "Enter an address.";
    invalidPort = way === "network" && !portInput?.validity.valid;
    if (addressError || invalidPort) {
      await tick();
      (addressError ? addressInput : portInput)?.focus();
      return;
    }
    await pick({
      transport: words.transport,
      endpoint: address.trim(),
      ...(way === "network" ? { port: Number(port) } : {}),
    });
  }
</script>

<div class="page-column connection-step">
  <h1 id="page-heading" tabindex="-1">{title}</h1>
  {#if !result}
    <p role="status">{words.looking}</p>
  {:else if radios.length}
    <p>BunnyUI opens only the one you pick.</p>
    <ul class="link-rows" aria-label="Radios">
      {#each radios as radio (`${radio.endpoint}|${radio.port}`)}
        <li>
          {#if radio.source_id}
            <div class="link-row link-row-static">
              <strong><bdi>{radioTitle(radio)}</bdi></strong>
              <span class="metadata">{radioDetail(radio)}</span>
            </div>
          {:else}
            <button
              type="button"
              class="link-row"
              aria-busy={pending === radio.endpoint || undefined}
              onclick={() => void choose(radio)}
            >
              <strong><bdi>{radioTitle(radio)}</bdi></strong>
              <span class="metadata">{radioDetail(radio)}</span>
            </button>
          {/if}
        </li>
      {/each}
    </ul>
    {#if way === "usb" && lookAlike(radios)}<p class="field-hint">
        Not sure which? Unplug one and look again.
      </p>{/if}
  {:else if result.state === "not_set_up"}
    <p>
      This installation has no access to it. The deployment guide shows how to
      allow it.
    </p>
  {:else if result.state === "unavailable"}
    <p>Nothing was changed. Try again in a moment.</p>
  {:else}
    <p>{words.help}</p>
  {/if}
  <p class="field-error" role="alert">{error}</p>
  <p class="sr-only" role="status">{said}</p>
  {#if result}
    {#if result.state !== "not_set_up"}
      <Button
        variant={radios.length ? "secondary" : "primary"}
        onclick={() => void search()}
      >
        Look again
      </Button>
    {/if}
    <Advanced label="Advanced: enter the address yourself">
      <form class="step-form" novalidate onsubmit={useAddress}>
        <PickField
          id="radio-address"
          label={words.address}
          hint={words.hint}
          options={radios.map((radio) => [radio.endpoint, radioTitle(radio)])}
          unlisted={way === "usb" ? "No radio is plugged in there now." : ""}
          bind:value={
            () => address,
            (value) => {
              address = value;
              addressError = "";
            }
          }
          error={addressError}
          bind:inputElement={addressInput}
          required
          maxlength={253}
        />
        {#if way === "network"}
          <PortField
            id="radio-port"
            invalid={invalidPort}
            bind:input={portInput}
            bind:value={
              () => port,
              (value) => {
                port = value;
                invalidPort = false;
              }
            }
          />
        {/if}
        <Button type="submit" pending={Boolean(pending)}>
          Check this address
        </Button>
      </form>
    </Advanced>
  {/if}
</div>
