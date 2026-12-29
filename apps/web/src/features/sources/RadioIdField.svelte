<script lang="ts">
  import { type ComponentProps, onMount } from "svelte";
  import { knownRadios } from "../../shared/known-radios";
  import type { Option } from "../../shared/suggest";
  import PickField from "../../ui/PickField.svelte";

  let {
    value = $bindable(),
    ...rest
  }: Omit<ComponentProps<typeof PickField>, "options" | "unlisted"> = $props();
  let options = $state.raw<readonly Option[]>([]);

  onMount(() => {
    const controller = new AbortController();
    // Without the list, the ID can still be typed.
    knownRadios(controller.signal).then(
      (radios) => {
        options = radios;
      },
      () => undefined,
    );
    return () => controller.abort();
  });
</script>

<PickField
  {...rest}
  bind:value
  required
  {options}
  unlisted={/^![0-9a-f]{8}$/i.test(value?.trim() ?? "")
    ? "BunnyUI has not heard this radio yet."
    : ""}
/>
