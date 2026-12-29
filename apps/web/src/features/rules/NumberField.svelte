<script lang="ts">
  import type { Snippet } from "svelte";
  import RuleField from "./RuleField.svelte";
  let {
    label,
    path,
    hint = "",
    value = $bindable(),
    min,
    max,
    step = "any",
    toShown = (stored) => stored,
    toStored = (shown) => shown,
    unitChoice,
    hideNumber = false,
    onedit,
  }: {
    label: string;
    path: string;
    hint?: string;
    value: number | null | undefined;
    min?: number;
    max?: number;
    step?: number | "any";
    toShown?: (value: number) => number;
    toStored?: (value: number) => number;
    unitChoice?: Snippet<[boolean, string | undefined]>;
    hideNumber?: boolean;
    onedit?: () => void;
  } = $props();

  const displayed = $derived(typeof value === "number" ? toShown(value) : "");
  // Keep the native input text while typing, including unfinished decimals.
  let editing = $state.raw<{
    displayed: number | "";
    stored: typeof value;
  } | null>(null);

  function input(field: HTMLInputElement): void {
    const shown = field.valueAsNumber;
    onedit?.();
    if (editing?.displayed === shown) value = editing.stored;
    else if (Number.isNaN(shown)) value = null;
    else if (displayed !== shown) value = toStored(shown);
  }
</script>

<RuleField {label} {path} {hint}>
  {#snippet children(attributes)}
    {#snippet numberInput()}
      <input
        {...attributes}
        type="number"
        inputmode="decimal"
        {min}
        {max}
        {step}
        value={editing?.displayed ?? displayed}
        onfocus={() => (editing ??= { displayed, stored: value })}
        oninput={({ currentTarget }) => input(currentTarget)}
        onblur={({ currentTarget }) => {
          if (!currentTarget.validity.badInput) editing = null;
        }}
      />
    {/snippet}
    {#if unitChoice}
      <div class={{ "rule-duration": !hideNumber }}>
        {#if !hideNumber}{@render numberInput()}{/if}
        {@render unitChoice(
          attributes.disabled,
          hideNumber ? attributes.id : undefined,
        )}
      </div>
    {:else}
      {@render numberInput()}
    {/if}
  {/snippet}
</RuleField>
