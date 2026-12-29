<script lang="ts">
  import { onDestroy, untrack } from "svelte";
  import { MutationKey } from "../../shared/api";
  import {
    keepFocus,
    pageHeading,
    restoreFocusToHeading,
  } from "../../shared/focus";
  import { MESH_GROUP_HINT } from "../../shared/record-labels";
  import {
    type Channel,
    type Network,
    sourcesApi,
  } from "../../shared/sources-api";
  import Advanced from "../../ui/Advanced.svelte";
  import Button from "../../ui/Button.svelte";
  import Field from "../../ui/Field.svelte";
  import ChannelKeyForm from "./ChannelKeyForm.svelte";
  import { sourceError } from "./source-errors";
  import { networksFor } from "./source-item";

  let {
    networks,
    oncreatednetwork,
  }: {
    networks: Network[];
    oncreatednetwork: (network: Network) => void;
  } = $props();

  // MeshCore radios are named by their whole public key, and need no channel password here.
  const own = $derived(networksFor("meshtastic", networks));
  let picked = $state("");
  const network = $derived(own.find(({ id }) => id === picked) ?? own[0]);
  let channels = $state.raw<Channel[] | null>(null);
  let error = $state("");
  let status = $state("");
  /** The open form: a new key, or another key for a channel. */
  let editing = $state.raw<{ channel: Channel | null } | null>(null);
  let name = $state("");
  let nameError = $state("");
  let creating = $state(false);
  let reading: AbortController | undefined;
  const keys = new MutationKey();
  const controller = new AbortController();
  onDestroy(() => {
    reading?.abort();
    controller.abort();
  });

  async function read(id: string): Promise<void> {
    reading?.abort();
    const { signal } = (reading = new AbortController());
    try {
      const list = await sourcesApi.channels(id, signal);
      if (!signal.aborted) channels = list;
    } catch (failure) {
      if (!signal.aborted) error = sourceError(failure);
    }
  }

  function again(): void {
    error = "";
    if (network) void read(network.id);
  }

  const networkId = $derived(network?.id);
  $effect(() => {
    const id = networkId;
    untrack(() => {
      channels = null;
      error = "";
      if (id) void read(id);
    });
  });

  function close(result: { status?: string; error?: string } = {}): void {
    editing = null;
    status = result.status ?? "";
    error = result.error ?? "";
    if (network) void read(network.id);
    void restoreFocusToHeading();
  }

  async function create(): Promise<void> {
    if (creating) return;
    status = "";
    nameError = name.trim() ? "" : "Enter a name for the new mesh group.";
    if (nameError) {
      document.getElementById("new-mesh")?.focus();
      return;
    }
    creating = true;
    const body = { name: name.trim(), protocol: "meshtastic" as const };
    try {
      const made = await sourcesApi.createNetwork(
        body,
        keys.forBody(body),
        controller.signal,
      );
      if (controller.signal.aborted) return;
      keys.reset();
      name = "";
      oncreatednetwork(made);
      picked = made.id;
      status = `Mesh group added: ${made.name}.`;
    } catch (failure) {
      if (!controller.signal.aborted) nameError = sourceError(failure);
    } finally {
      creating = false;
    }
  }
</script>

{#if editing && network}
  <ChannelKeyForm {network} channel={editing.channel} onclose={close} />
{:else}
  <h1 id="page-heading" tabindex="-1">Channel passwords</h1>
  <p>
    Messages from an MQTT server are encrypted. BunnyUI reads those of a channel
    when you save its password here. The channels of a connected radio need
    none. The Meshtastic app calls the password the key, or PSK.
  </p>
  {#if own.length > 1}
    <div class="ui-field">
      <label for="channel-mesh">Mesh group</label><select
        id="channel-mesh"
        value={network?.id}
        onchange={({ currentTarget }) => {
          picked = currentTarget.value;
          status = "";
        }}
      >
        {#each own as { id, name } (id)}<option value={id}>
            {name}
          </option>{/each}
      </select>
    </div>
  {/if}
  {#if channels?.length}
    <ul class="link-rows" aria-label="Channel passwords">
      {#each channels as channel (channel.id)}
        <li class="link-row link-row-static action-row">
          <div>
            <strong><bdi>{channel.name}</bdi></strong>
            <span class="metadata">
              {channel.key_set ? "Password saved" : "No password"}, {channel.mode ===
              "aes_ccm"
                ? "AES-CCM"
                : "AES-CTR"}, version {channel.revision}
            </span>
          </div>
          <Button
            aria-label={`Replace password of ${channel.name}`}
            onclick={() => {
              editing = { channel };
              void restoreFocusToHeading();
            }}
          >
            Replace password
          </Button>
        </li>
      {/each}
    </ul>
  {:else if channels || !network}
    <p>{network ? "No passwords yet." : "Add a mesh group first."}</p>
  {:else if !error}
    <p class="action-status" role="status">Loading channel passwords…</p>
  {/if}
  <p class="field-error" role="alert">{error}</p>
  <p class="action-status" role="status">{status}</p>
  <div class="actions">
    {#if error && !channels}
      <Button onclick={() => void keepFocus(again, [pageHeading])}>
        Try again
      </Button>
    {:else if network}
      <Button
        variant="primary"
        onclick={() => {
          editing = { channel: null };
          void restoreFocusToHeading();
        }}
      >
        Add a password
      </Button>
    {/if}
  </div>
  {#if network}
    <Advanced label="Advanced: another mesh group">
      {@render addMesh()}
    </Advanced>
  {:else}
    {@render addMesh()}
  {/if}
{/if}

{#snippet addMesh()}
  <form
    class="page-column"
    novalidate
    onsubmit={(event) => {
      event.preventDefault();
      void keepFocus(create, [pageHeading]);
    }}
  >
    <Field
      id="new-mesh"
      label="Name of the new mesh group"
      hint={`${MESH_GROUP_HINT} You cannot rename or delete it later.`}
      bind:value={name}
      maxlength={120}
      error={nameError}
    />
    <div class="actions">
      <Button
        type="submit"
        variant={network ? "secondary" : "primary"}
        pending={creating}
      >
        Add mesh group
      </Button>
    </div>
  </form>
{/snippet}
