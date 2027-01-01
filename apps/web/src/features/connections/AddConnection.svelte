<script lang="ts">
  import { MutationKey } from "../../shared/api";
  import type { RadioAddressInput } from "../../shared/radio-setup-api";
  import { radioSetupApi } from "../../shared/radio-setup-api";
  import CheckStep from "./CheckStep.svelte";
  import InternetStep from "./InternetStep.svelte";
  import ResultStep from "./ResultStep.svelte";
  import SearchStep from "./SearchStep.svelte";
  import WayStep from "./WayStep.svelte";
  import { ADD, type Way, WAYS } from "./words";

  let {
    step,
    radios,
    offerDevices,
    onnavigate,
    onvisit,
  }: {
    /** The last part of the address: a way, a check, or a source. */
    step: string;
    /** How many radios the map has. */
    radios: number;
    offerDevices: boolean;
    onnavigate: (event: MouseEvent, href: string) => void;
    onvisit: (path: string) => void;
  } = $props();

  const checkKey = new MutationKey();

  /** The server keeps the check, so its ID is the address of the next step. */
  async function begin(
    address: RadioAddressInput,
    sure = false,
  ): Promise<void> {
    const from = visit;
    const check = await radioSetupApi.begin(address, checkKey.forBody(address));
    // A late answer does not pull the person back.
    if (visit === from) {
      checkKey.reset();
      if (sure) certain = check.id;
      onvisit(`${ADD}/${check.id}`);
    }
  }
  /** The check of a radio that the person already named with the press. */
  let certain = $state("");
  /** Grows when the person leaves a step, also when they come back to the same one. */
  let visit = 0;
  $effect(() => {
    void step;
    return () => {
      visit += 1;
      checkKey.reset();
    };
  });
</script>

{#key step}
  {#if !step}
    <WayStep {begin} {radios} {onnavigate} />
  {:else if Object.hasOwn(WAYS, step)}
    <SearchStep way={step as Way} {begin} />
  {:else if step.startsWith("internet")}
    <InternetStep sourceId={step.slice(9) || null} {onvisit} />
  {:else if step.startsWith("source-")}
    <ResultStep sourceId={step} {radios} {offerDevices} {onnavigate} />
  {:else}
    <CheckStep
      id={step}
      sure={step === certain}
      {radios}
      {offerDevices}
      {begin}
      {onnavigate}
      {onvisit}
    />
  {/if}
{/key}
