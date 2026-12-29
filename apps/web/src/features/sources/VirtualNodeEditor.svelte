<script lang="ts">
  import { type Snippet, tick } from "svelte";
  import {
    errorMessage,
    isRevisionConflict,
    isUnauthorized,
  } from "../../shared/api";
  import type { DirectSource } from "../../shared/direct-sources-api";
  import { focusInvalidControl } from "../../shared/form-validation";
  import {
    type VirtualNode,
    virtualNodesApi,
  } from "../../shared/virtual-nodes-api";
  import Advanced from "../../ui/Advanced.svelte";
  import Button from "../../ui/Button.svelte";
  import Field from "../../ui/Field.svelte";
  import Notice from "../../ui/Notice.svelte";
  import { nativeIdentityError } from "./identity";
  import RadioIdField from "./RadioIdField.svelte";
  import { formBody, type VirtualNodeForm } from "./virtual-node-form";
  import {
    defaultName,
    MAX_APPS,
    MAX_NAME,
    type VirtualNodeDraft,
  } from "./virtual-nodes";

  let {
    form = $bindable(),
    open = $bindable(false),
    radios,
    canEnable,
    first = false,
    onsaved,
    onturnon,
    onclose,
    more,
  }: {
    form: VirtualNodeForm;
    /** The advanced section. */
    open?: boolean;
    radios: DirectSource[];
    canEnable: boolean;
    /** Nothing exists yet, so the form is the page itself and asks less. */
    first?: boolean;
    onsaved: (node: VirtualNode) => void;
    /** Asks who may connect, and then creates it turned on. */
    onturnon: (settings: VirtualNodeDraft) => void;
    /** Drops the answers. */
    onclose: () => void;
    /** What else belongs into the advanced section. */
    more?: Snippet;
  } = $props();
  let targetError = $state("");
  let element: HTMLFormElement | undefined;
  const node = $derived(form.node);
  const locked = $derived(form.saving || form.outdated);
  const radio = $derived(
    radios.find((item) => item.id === form.values.source_id)?.settings.name ??
      "the radio",
  );

  /** What the form holds, or nothing while a value is wrong. */
  async function read(): Promise<VirtualNodeDraft | null> {
    form.error = "";
    targetError =
      form.remote && nativeIdentityError(form.target)
        ? "Enter the ID of the radio as ! followed by eight characters from 0 to 9 and a to f."
        : "";
    if (targetError || !element?.checkValidity()) {
      await tick();
      focusInvalidControl(element);
      return null;
    }
    return formBody(form, radio);
  }

  async function save(): Promise<void> {
    if (locked) return;
    // The answer can come when the person is on another page.
    const sent = form;
    const body = await read();
    if (!body) return;
    const key = sent.keys.forBody(body);
    sent.saving = true;
    try {
      const saved = sent.node
        ? await virtualNodesApi.save(
            sent.node.id,
            { ...body, revision: sent.node.revision },
            key,
          )
        : await virtualNodesApi.create(body, key);
      onsaved(saved);
    } catch (failure) {
      if (isUnauthorized(failure)) return;
      sent.error = errorMessage(failure);
      sent.outdated = isRevisionConflict(failure);
    } finally {
      sent.saving = false;
    }
  }

  async function submit(): Promise<void> {
    if (node || !canEnable) return save();
    const body = await read();
    if (body) onturnon(body);
  }
</script>

{#snippet name()}
  <Field
    id="virtual-node-name"
    label="Name"
    bind:value={
      () => form.name ?? defaultName(radio), (value) => (form.name = value)
    }
    maxlength={MAX_NAME}
    hint="Only BunnyUI shows it. The app shows the name of the radio."
  />
{/snippet}

<form
  class="page-column virtual-node-editor"
  aria-labelledby="page-heading"
  novalidate
  bind:this={element}
  onsubmit={(event) => {
    event.preventDefault();
    void submit();
  }}
>
  <fieldset class="source-fieldset" disabled={locked}>
    {#if !first}{@render name()}{/if}
    <div class="ui-field">
      <label for="virtual-node-radio">Radio</label>
      <select
        id="virtual-node-radio"
        required
        bind:value={form.values.source_id}
      >
        {#each radios as item (item.id)}<option value={item.id}>
            {item.settings.name}
          </option>{/each}
      </select>
    </div>
    <label class="ui-check">
      <input type="checkbox" bind:checked={form.values.can_send} /><span>
        Let the app send messages and requests
      </span>
    </label>
  </fieldset>
  <Advanced
    label={!first
      ? "Advanced: port and networks"
      : more
        ? "Advanced: name, port, networks, and Tailscale"
        : "Advanced: name, port, and networks"}
    bind:open
  >
    <fieldset class="source-fieldset" disabled={locked}>
      {#if first}{@render name()}{/if}
      <div class="ui-field">
        <label for="virtual-node-port">Port</label>
        <input
          id="virtual-node-port"
          type="number"
          required
          min="1024"
          max="65535"
          aria-describedby="virtual-node-port-hint"
          bind:value={form.values.port}
        />
        <p class="field-hint" id="virtual-node-port-hint">
          Meshtastic apps expect 4403. With any other number, also enter it in
          the app.
        </p>
      </div>
      <div class="ui-field">
        <label for="virtual-node-limit">Apps at the same time</label>
        <input
          id="virtual-node-limit"
          type="number"
          required
          min="1"
          max={MAX_APPS}
          aria-describedby="virtual-node-limit-hint"
          bind:value={form.values.max_sessions}
        />
        <p class="field-hint" id="virtual-node-limit-hint">
          How many phones and computers can use it together, up to {MAX_APPS}.
        </p>
      </div>
      <fieldset class="source-fieldset virtual-node-choices">
        <legend>Where can the phone connect from?</legend>
        <label class="ui-check">
          <input type="checkbox" bind:checked={form.values.lan} />Your home
          network, such as your Wi-Fi
        </label>
        <label class="ui-check">
          <input type="checkbox" bind:checked={form.values.tailnet} />Anywhere,
          through Tailscale
        </label>
        <p class="field-hint">
          Tailscale is a private network between your own devices. There is no
          password, so every device in a network that you choose can connect.
          Apps on the BunnyUI computer always can.
        </p>
      </fieldset>
      <!-- Nearly everybody wants the whole mesh, so nobody has to choose it. -->
      <div>
        <label class="ui-check">
          <input
            type="checkbox"
            bind:checked={form.remote}
            aria-describedby="virtual-node-one-hint"
          />
          Show only one radio in the app
        </label>
        <p class="field-hint" id="virtual-node-one-hint">
          For talking to a single radio, such as one of yours on a far roof. The
          app then shows no other radio, and {radio} passes on everything that you
          send to it.
        </p>
      </div>
      {#if form.remote}
        <RadioIdField
          id="virtual-node-target"
          label="Radio to show"
          bind:value={form.target}
          maxlength={20}
          hint="Pick a radio by its name, or enter an ID such as !1234abcd. The app can send it messages, traceroutes, and requests. It cannot read or change its settings."
          error={targetError}
        />
      {/if}
    </fieldset>
    {@render more?.()}
  </Advanced>
  {#if node && (form.values.lan || form.values.tailnet)}<Notice
      title="No password protects it"
    >
      Every device that can reach this port can read the radio's messages{form
        .values.can_send
        ? ", can send as the radio,"
        : ""}
      and receives the channel passwords.
      {#if form.values.lan}On the local network, the connection is also not
        encrypted.{/if}
      {#if node.settings.enabled}It is on now, so a change applies at once, and
        connected apps have to connect again.{/if}
    </Notice>{/if}
  <p class="field-error" role="alert">{form.error}</p>
  <div class="actions">
    <Button
      type="submit"
      variant="primary"
      pending={form.saving}
      disabled={form.outdated}
    >
      {form.saving
        ? "Saving…"
        : node || !canEnable
          ? "Save"
          : "Turn on for my phone"}
    </Button>
    {#if open && !node && canEnable}<Button
        disabled={locked}
        onclick={() => void save()}
      >
        Save, but keep it off
      </Button>{/if}
    {#if !first}<Button onclick={onclose} disabled={form.saving}>
        {form.outdated ? "Close and reload" : "Cancel"}
      </Button>{/if}
  </div>
</form>
