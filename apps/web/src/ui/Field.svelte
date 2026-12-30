<script lang="ts">
  import type { Snippet } from "svelte";
  import type { HTMLInputAttributes } from "svelte/elements";
  let {
    id,
    label,
    value = $bindable(""),
    type = "text",
    hint = "",
    match = "",
    error = "",
    autocomplete,
    inputmode,
    required = false,
    disabled = false,
    minlength,
    maxlength = 256,
    control,
    inputElement = $bindable<HTMLInputElement | undefined>(undefined),
  }: {
    id: string;
    label: string;
    value?: string;
    type?: "text" | "password" | "search" | "date" | "datetime-local";
    hint?: string;
    /** What the value stands for, such as the name of a radio. */
    match?: string;
    error?: string;
    autocomplete?: HTMLInputAttributes["autocomplete"];
    inputmode?: HTMLInputAttributes["inputmode"];
    required?: boolean;
    disabled?: boolean;
    minlength?: number;
    maxlength?: number;
    /** Another control in place of the plain input. */
    control?: Snippet<[HTMLInputAttributes & { id: string }]>;
    inputElement?: HTMLInputElement;
  } = $props();
  const attributes = $derived({
    id,
    name: id,
    inputmode,
    required,
    disabled,
    minlength,
    maxlength,
    "aria-invalid": error ? ("true" as const) : undefined,
    "aria-describedby":
      [
        match ? `${id}-match` : "",
        hint ? `${id}-hint` : "",
        error ? `${id}-error` : "",
      ]
        .filter(Boolean)
        .join(" ") || undefined,
  });
</script>

<div class="ui-field">
  <label for={id}>{label}</label>
  {#if control}{@render control(attributes)}{:else}<input
      {...attributes}
      bind:this={inputElement}
      {type}
      {value}
      {autocomplete}
      oninput={(event) => {
        value = event.currentTarget.value;
      }}
    />{/if}
  {#if match}<p class="field-match" id={`${id}-match`}>
      <bdi>{match}</bdi>
    </p>{/if}
  {#if hint}<p class="field-hint" id={`${id}-hint`}>{hint}</p>{/if}
  {#if error}<p class="field-error" id={`${id}-error`}>{error}</p>{/if}
</div>
