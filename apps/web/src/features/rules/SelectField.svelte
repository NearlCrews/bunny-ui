<script lang="ts" generics="T extends string">
  import RuleField from "./RuleField.svelte";
  import { type Labels, label as labelFor } from "./labels";
  let {
    label,
    path = "",
    hint = "",
    value,
    options,
    labels = {},
    block,
    placeholder = "",
    onchange,
  }: {
    label: string;
    path?: string;
    hint?: string;
    value: T;
    options: readonly T[];
    labels?: Labels;
    /** Says why an option is unavailable. The selected one always stays visible. */
    block?: (option: T) => string;
    placeholder?: string;
    onchange: (value: T) => void;
  } = $props();
</script>

<RuleField {label} {path} {hint}>
  {#snippet children(attributes)}
    <select
      {...attributes}
      {value}
      onchange={(event) => onchange(event.currentTarget.value as T)}
    >
      {#if placeholder}<option value="">{placeholder}</option>{/if}
      {#if value && !options.includes(value)}
        <option {value}>{labels[value] ?? "Not available now"}</option>
      {/if}
      {#each options as option (option)}
        {const reason = $derived(block?.(option) ?? "")}
        <option value={option} disabled={reason !== ""}>
          {labelFor(labels, option)}{reason && ` (${reason})`}
        </option>
      {/each}
    </select>
  {/snippet}
</RuleField>
