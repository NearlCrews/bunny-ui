<script lang="ts">
  import {
    chosenRadio,
    radioChoices,
    radioOptions,
  } from "../../shared/radio-choice";
  import Button from "../../ui/Button.svelte";
  import Suggest from "../../ui/Suggest.svelte";
  import RuleField from "./RuleField.svelte";
  import { removeEntry } from "./focus";
  import { ruleForm } from "./form";
  let {
    label,
    path,
    values = $bindable(),
  }: { label: string; path: string; values: string[] } = $props();
  const form = ruleForm();
  let entry = $state("");
  const choices = $derived(radioChoices(form.nodes));
  const nameOf = (node: string): string =>
    form.nodes.find((item) => item.id === node)?.name ?? node;

  /** A name from the list, or an ID that the service checks. */
  function add(): void {
    const text = entry.trim();
    if (!text) return;
    const node = chosenRadio(choices, text)?.id ?? text;
    if (!values.includes(node)) values = [...values, node];
    entry = "";
  }
</script>

<RuleField {label} {path} hint="Pick a radio from the list, then add it.">
  {#snippet children(attributes)}
    <div class="rule-node-entry">
      <Suggest
        {...attributes}
        options={radioOptions(choices)}
        maxlength={160}
        bind:value={entry}
        onkeydown={(event: KeyboardEvent) => {
          if (event.key !== "Enter") return;
          event.preventDefault();
          add();
        }}
      />
      <Button disabled={attributes.disabled} data-add onclick={add}>
        Add radio
      </Button>
    </div>
  {/snippet}
</RuleField>
{#if values.length}
  <ul class="rule-node-list">
    {#each values as node (node)}
      <li>
        <span><bdi>{nameOf(node)}</bdi></span>
        <Button
          variant="quiet"
          disabled={form.disabled}
          aria-label={`Remove radio ${nameOf(node)}`}
          data-remove
          onclick={(event) =>
            void removeEntry(event, () => {
              values = values.filter((item) => item !== node);
            })}
        >
          Remove
        </Button>
      </li>
    {/each}
  </ul>
{/if}
