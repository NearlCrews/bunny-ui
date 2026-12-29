<script lang="ts">
  import type { ComponentProps } from "svelte";
  import type { Option } from "../shared/suggest";
  import Field from "./Field.svelte";
  import Suggest from "./Suggest.svelte";

  let {
    value = $bindable(""),
    inputElement = $bindable<HTMLInputElement | undefined>(undefined),
    options,
    unlisted = "",
    ...rest
  }: Omit<
    ComponentProps<typeof Field>,
    "control" | "match" | "type" | "autocomplete"
  > & {
    /** Values to pick from, each with its name. Any other value can be typed. */
    options: readonly Option[];
    /** Said while the value is none of the options. */
    unlisted?: string;
  } = $props();

  const typed = $derived(value.trim().toLowerCase());
  const match = $derived.by(() => {
    if (!typed) return "";
    const option = options.find(([item]) => item.toLowerCase() === typed);
    if (!option) return unlisted;
    return option[1] === option[0] ? "" : option[1];
  });
</script>

<Field {...rest} {match}>
  {#snippet control(attributes)}
    <Suggest {...attributes} {options} bind:value bind:inputElement />
  {/snippet}
</Field>
