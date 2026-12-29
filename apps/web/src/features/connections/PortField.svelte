<script lang="ts">
  let {
    id,
    value = $bindable(),
    input = $bindable(),
    hint,
    invalid,
  }: {
    id: string;
    value: string;
    input?: HTMLInputElement;
    hint?: string;
    invalid: boolean;
  } = $props();

  const describedBy = $derived(
    [hint ? `${id}-hint` : "", invalid ? `${id}-error` : ""]
      .filter(Boolean)
      .join(" ") || undefined,
  );
</script>

<div class="ui-field">
  <label for={id}>Port</label>
  <input
    bind:this={input}
    {id}
    {value}
    type="number"
    min="1"
    max="65535"
    step="1"
    required
    aria-invalid={invalid ? "true" : undefined}
    aria-describedby={describedBy}
    oninput={(event) => (value = event.currentTarget.value)}
  />
  {#if hint}<p class="field-hint" id={`${id}-hint`}>{hint}</p>{/if}
  {#if invalid}<p class="field-error" id={`${id}-error`}>
      Enter a whole number from 1 to 65535.
    </p>{/if}
</div>
