<script lang="ts">
  import { errorMessage, isUnauthorized } from "../../shared/api";
  import { keepFocus } from "../../shared/focus";
  import {
    type Conversation,
    type MessageRadio,
    messagesApi,
  } from "../../shared/messages-api";
  import { chosenRadio, radioChoices } from "../../shared/radio-choice";
  import type { Snapshot } from "../../shared/types";
  import Advanced from "../../ui/Advanced.svelte";
  import Button from "../../ui/Button.svelte";
  import RadioField from "../../ui/RadioField.svelte";
  import type { NewConversationForm } from "./draft";

  let {
    form = $bindable(),
    radios,
    snapshot,
    onopened,
    onexpired,
  }: {
    form: NewConversationForm;
    radios: readonly MessageRadio[];
    snapshot: Snapshot | null;
    onopened: (conversation: Conversation) => void;
    onexpired: () => void;
  } = $props();

  const id = $props.id();
  let pending = $state(false);
  let error = $state("");
  let unknown = $state("");
  const radio = $derived(
    radios.find((item) => item.source_id === form.sourceId) ?? radios[0],
  );
  const nodes = $derived(
    (snapshot?.nodes ?? []).filter(
      (node) =>
        node.protocol === "meshtastic" && node.network_id === radio?.network_id,
    ),
  );

  async function open(): Promise<void> {
    if (pending || !radio) return;
    const node = chosenRadio(radioChoices(nodes), form.entry);
    if (!node) {
      unknown = "Choose a radio from the list.";
      document.getElementById(`${id}-node`)?.focus();
      return;
    }
    pending = true;
    error = unknown = "";
    try {
      onopened(await messagesApi.open(radio.source_id, node.id));
      form.entry = "";
    } catch (failure) {
      if (isUnauthorized(failure)) onexpired();
      else error = errorMessage(failure);
    } finally {
      pending = false;
    }
  }
</script>

<Advanced label="Write to one radio" bind:open={form.expanded}>
  {#if !form.expanded}<!-- The list of nodes can be long. -->
  {:else if radio}
    <form
      data-text="kept"
      onsubmit={(event) => {
        event.preventDefault();
        void keepFocus(open, []);
      }}
    >
      <RadioField
        id={`${id}-node`}
        label="Radio"
        {nodes}
        bind:value={
          () => form.entry,
          (value) => {
            form.entry = value;
            unknown = "";
          }
        }
        error={unknown}
      />
      {#if radios.length > 1}
        <div class="ui-field">
          <label for={`${id}-radio`}>Send from</label>
          <select
            id={`${id}-radio`}
            bind:value={
              () => radio.source_id, (value) => (form.sourceId = value)
            }
          >
            {#each radios as item (item.source_id)}<option
                value={item.source_id}
              >
                {item.name}
              </option>{/each}
          </select>
        </div>
      {/if}
      <p id={`${id}-error`} class="field-error" role="alert">{error}</p>
      <Button type="submit" {pending}>Open conversation</Button>
    </form>
  {:else}
    <p class="metadata">Connect a radio in Settings first.</p>
  {/if}
</Advanced>
