<script lang="ts">
  import type { Snippet } from "svelte";
  import TextCount from "../../ui/TextCount.svelte";
  import { ruleForm } from "./form";
  let {
    label,
    path = "",
    hint = "",
    count,
    children,
  }: {
    label: string;
    /** The path that the service uses for problems with this field. */
    path?: string;
    hint?: string;
    /** Shows how much of a limited text is used. */
    count?: { text: string; limit: number; measure: (text: string) => number };
    children: Snippet<
      [
        {
          id: string;
          disabled: boolean;
          "aria-invalid": "true" | undefined;
          "aria-describedby": string | undefined;
        },
      ]
    >;
  } = $props();
  const id = $props.id();
  const form = ruleForm();
  const error = $derived(path ? form.problem(path) : "");
</script>

<div class="ui-field">
  <label for={id}>{label}</label>
  {@render children({
    id,
    disabled: form.disabled,
    "aria-invalid": error ? "true" : undefined,
    "aria-describedby":
      [count && `${id}-size`, hint && `${id}-hint`, error && `${id}-error`]
        .filter(Boolean)
        .join(" ") || undefined,
  })}
  {#if count}<TextCount id={`${id}-size`} {...count} />{/if}
  {#if hint}<p class="field-hint" id={`${id}-hint`}>{hint}</p>{/if}
  {#if error}<p class="field-error" id={`${id}-error`}>{error}</p>{/if}
</div>
