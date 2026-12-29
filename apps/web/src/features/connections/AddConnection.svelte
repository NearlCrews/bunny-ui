<script lang="ts">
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
    onnavigate,
    onvisit,
  }: {
    /** The last part of the address: a way, a check, or a source. */
    step: string;
    /** How many radios the map has. */
    radios: number;
    onnavigate: (event: MouseEvent, href: string) => void;
    onvisit: (path: string) => void;
  } = $props();

  /** The server keeps the check, so its ID is the address of the next step. */
  async function begin(address: RadioAddressInput): Promise<void> {
    const from = visit;
    const check = await radioSetupApi.begin(address, crypto.randomUUID());
    // A late answer does not pull the person back.
    if (visit === from) onvisit(`${ADD}/${check.id}`);
  }
  /** Grows when the person leaves a step, also when they come back to the same one. */
  let visit = 0;
  $effect(() => {
    void step;
    return () => {
      visit += 1;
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
    <ResultStep sourceId={step} {radios} {onnavigate} />
  {:else}
    <CheckStep id={step} {radios} {begin} {onnavigate} {onvisit} />
  {/if}
{/key}
