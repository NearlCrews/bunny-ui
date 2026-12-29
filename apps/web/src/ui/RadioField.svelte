<script lang="ts">
  import type { ComponentProps } from "svelte";
  import {
    chosenRadio,
    type Named,
    radioChoices,
    radioOptions,
  } from "../shared/radio-choice";
  import PickField from "./PickField.svelte";

  let {
    value = $bindable(""),
    nodes,
    ...rest
  }: Omit<ComponentProps<typeof PickField>, "options" | "unlisted"> & {
    /** The radios to pick from. `chosenRadio` finds the one for the text. */
    nodes: readonly Named[];
  } = $props();
  const choices = $derived(radioChoices(nodes));
</script>

<PickField
  {...rest}
  bind:value
  options={radioOptions(choices)}
  maxlength={160}
  unlisted={rest.error || chosenRadio(choices, value)
    ? ""
    : "Choose a radio from the list."}
/>
