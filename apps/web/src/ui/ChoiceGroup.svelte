<script lang="ts" generics="Value extends string">
  let {
    legend,
    options,
    value,
    hint = "",
    onchange,
  }: {
    legend: string;
    /** The hint says in one short sentence what a choice does. */
    options: readonly { value: Value; label: string; hint?: string }[];
    value: string;
    hint?: string;
    onchange: (value: Value) => void;
  } = $props();
  const name = $props.id();
</script>

<fieldset
  class="choice-group"
  aria-describedby={hint ? `${name}-hint` : undefined}
>
  <legend>{legend}</legend>
  {#each options as option (option.value)}
    <label>
      <input
        type="radio"
        {name}
        value={option.value}
        checked={value === option.value}
        onchange={() => onchange(option.value)}
      />
      {#if option.hint}
        <span>
          {option.label}
          <span class="metadata">{option.hint}</span>
        </span>
      {:else}{option.label}{/if}
    </label>
  {/each}
  {#if hint}<p class="metadata" id={`${name}-hint`}>{hint}</p>{/if}
</fieldset>
