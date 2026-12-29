<script lang="ts" generics="T extends string | number">
  import { ruleForm } from "./form";
  let {
    legend,
    path,
    hint = "",
    empty = "",
    options,
    values = $bindable(),
  }: {
    legend: string;
    path: string;
    hint?: string;
    /** Says why there is nothing to select. */
    empty?: string;
    options: ReadonlyArray<{ value: T; label: string }>;
    values: T[];
  } = $props();
  const id = $props.id();
  const form = ruleForm();
  const error = $derived(form.problem(path));
</script>

<!-- Without a choice that can take focus, the group itself receives it. -->
<fieldset
  class="rule-choices"
  {...error && !options.length ? { tabindex: -1, "data-invalid": true } : {}}
  aria-describedby={[hint && `${id}-hint`, error && `${id}-error`]
    .filter(Boolean)
    .join(" ") || undefined}
>
  <legend>{legend}</legend>
  <div class="rule-choice-list">
    {#each options as option (option.value)}
      <label class="rule-check">
        <input
          type="checkbox"
          disabled={form.disabled}
          aria-invalid={error ? "true" : undefined}
          checked={values.includes(option.value)}
          onchange={(event) => {
            const { checked } = event.currentTarget;
            // Keep the order of the options, whatever order they are chosen in.
            values = options
              .map((item) => item.value)
              .filter((item) =>
                item === option.value ? checked : values.includes(item),
              );
          }}
        />
        <span>{option.label}</span>
      </label>
    {:else}<p class="metadata">{empty}</p>{/each}
  </div>
  {#if hint}<p class="field-hint" id={`${id}-hint`}>{hint}</p>{/if}
  {#if error}<p class="field-error" id={`${id}-error`}>{error}</p>{/if}
</fieldset>
