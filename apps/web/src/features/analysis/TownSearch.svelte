<script lang="ts">
  import { onDestroy, tick } from "svelte";
  import { errorMessage, isUnauthorized } from "../../shared/api";
  import { keepFocus, pageHeading } from "../../shared/focus";
  import { focusInvalidControl } from "../../shared/form-validation";
  import { pluralize } from "../../shared/format";
  import { type Town, weatherApi } from "../../shared/weather-api";
  import Button from "../../ui/Button.svelte";
  import ChoiceGroup from "../../ui/ChoiceGroup.svelte";
  import Field from "../../ui/Field.svelte";
  import { distinctLabels, townText } from "./places";

  let {
    town = $bindable(),
    demonstration,
    onexpired,
  }: {
    /** The one that the person picked. */
    town: Town | null;
    demonstration: boolean;
    onexpired: () => void;
  } = $props();

  let words = $state("");
  let towns = $state.raw<readonly Town[]>([]);
  let pending = $state(false);
  let problem = $state("");
  let error = $state("");
  let form = $state<HTMLFormElement>();
  const controller = new AbortController();
  onDestroy(() => controller.abort());

  const options = $derived(
    distinctLabels(
      towns.map((item) => ({ label: townText(item), place: item.place })),
    ).map((label, index) => ({ value: String(index), label })),
  );

  async function lookUp(): Promise<void> {
    if (pending) return;
    problem = error = "";
    const asked = words.trim();
    if (asked.length < 2) problem = "Enter the name of a town.";
    else
      await keepFocus(async () => {
        pending = true;
        towns = [];
        town = null;
        try {
          const found = await weatherApi.towns(asked, controller.signal);
          towns = found.towns;
          // A list of one is the answer, and the person still adds it.
          if (towns.length === 1) town = towns[0] ?? null;
          if (!towns.length)
            problem =
              "No town found. Check the spelling, or leave out the country.";
        } catch (failure) {
          if (controller.signal.aborted) return;
          if (isUnauthorized(failure)) onexpired();
          else error = errorMessage(failure);
        } finally {
          pending = false;
        }
      }, [pageHeading]);
    if (!problem || controller.signal.aborted) return;
    await tick();
    focusInvalidControl(form);
  }
</script>

<form
  class="page-column"
  novalidate
  bind:this={form}
  aria-label="Look up a town"
  onsubmit={(event) => {
    event.preventDefault();
    void lookUp();
  }}
>
  <Field
    id="place-town"
    label="Town or city"
    maxlength={80}
    bind:value={words}
    hint="Such as Berlin, Germany"
    error={problem}
  />
  <p class="metadata">
    {demonstration
      ? "A demonstration. Nothing leaves BunnyUI."
      : "What you type goes to Open-Meteo."}
  </p>
  <div class="actions">
    <Button type="submit" variant={town ? "secondary" : "primary"} {pending}>
      Look it up
    </Button>
  </div>
  <p class="field-error" role="alert">{error}</p>
  <!-- The list says the same to a person who sees it. -->
  <p class={pending ? "action-status" : "sr-only"} role="status">
    {pending
      ? "Looking it up…"
      : towns.length
        ? `${pluralize(towns.length, "town")} found.`
        : problem}
  </p>
</form>
{#if towns.length}
  <ChoiceGroup
    legend="Which one?"
    {options}
    value={town ? String(towns.indexOf(town)) : ""}
    hint={demonstration
      ? "These towns are fictional."
      : "From Open-Meteo and GeoNames."}
    onchange={(value) => {
      town = towns[Number(value)] ?? null;
    }}
  />
{/if}
