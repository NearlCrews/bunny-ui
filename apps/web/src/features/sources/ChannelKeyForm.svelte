<script lang="ts">
  import { onDestroy, tick, untrack } from "svelte";
  import { isRevisionConflict, mayHaveArrived } from "../../shared/api";
  import { keepFocus, pageHeading } from "../../shared/focus";
  import { focusInvalidControl } from "../../shared/form-validation";
  import {
    type Channel,
    type Network,
    sourcesApi,
  } from "../../shared/sources-api";
  import Advanced from "../../ui/Advanced.svelte";
  import Button from "../../ui/Button.svelte";
  import ChoiceGroup from "../../ui/ChoiceGroup.svelte";
  import Field from "../../ui/Field.svelte";
  import { sourceError } from "./source-errors";

  let {
    network,
    channel,
    onclose,
  }: {
    network: Network;
    /** Null for a new key. */
    channel: Channel | null;
    onclose: (result?: { status?: string; error?: string }) => void;
  } = $props();

  let name = $state(untrack(() => channel?.name ?? ""));
  let mode = $state<"aes_ctr" | "aes_ccm">("aes_ctr");
  let key = $state("");
  let nameError = $state("");
  let keyError = $state("");
  let error = $state("");
  let saving = $state(false);
  let form = $state<HTMLFormElement>();
  const controller = new AbortController();
  onDestroy(() => {
    key = "";
    controller.abort();
  });

  async function save(): Promise<void> {
    if (saving) return;
    error = "";
    nameError = name.trim() ? "" : "Enter the name of the channel.";
    keyError = key.trim() ? "" : "Enter the password of the channel.";
    if (nameError || keyError) {
      await tick();
      focusInvalidControl(form);
      return;
    }
    const body = {
      name: name.trim(),
      mode: channel ? (channel.mode as typeof mode) : mode,
      key: key.trim(),
      ...(channel ? { revision: channel.revision } : {}),
    };
    // The key does not stay on the page, whatever the answer is.
    key = "";
    saving = true;
    try {
      const saved = await sourcesApi.saveChannel(
        network.id,
        body,
        crypto.randomUUID(),
        controller.signal,
      );
      if (!controller.signal.aborted)
        onclose({ status: `Password saved for ${saved.name}.` });
    } catch (failure) {
      if (controller.signal.aborted) return;
      // The list shows what is stored now, and its version tells whether the key arrived.
      if (mayHaveArrived(failure))
        onclose({
          error:
            "BunnyUI could not confirm that the password was saved. Compare the version in the list, then try again.",
        });
      else if (isRevisionConflict(failure))
        onclose({
          error:
            "Someone changed the password of this channel in the meantime. Replace it if you still want to.",
        });
      else error = `${sourceError(failure)} Enter the password again.`;
    } finally {
      if (!controller.signal.aborted) saving = false;
    }
  }
</script>

<h1 id="page-heading" tabindex="-1">
  {#if channel}New password for <bdi>{channel.name}</bdi>{:else}Add a password{/if}
</h1>
<form
  class="page-column"
  novalidate
  bind:this={form}
  onsubmit={(event) => {
    event.preventDefault();
    void keepFocus(save, [pageHeading]);
  }}
>
  <fieldset class="source-fieldset" disabled={saving}>
    {#if !channel}
      <Field
        id="channel-name"
        label="Channel"
        bind:value={name}
        required
        maxlength={32}
        error={nameError}
      />
    {/if}
    <Field
      id="channel-key"
      label="Password"
      type="password"
      hint="Copy it from the channel settings in the Meshtastic app, which calls it the key, or PSK. BunnyUI never shows it again."
      bind:value={key}
      required
      maxlength={128}
      autocomplete="new-password"
      error={keyError}
    />
    {#if !channel}
      <Advanced label="Advanced: kind of encryption">
        <ChoiceGroup
          legend="Encryption"
          options={[
            { value: "aes_ctr", label: "AES-CTR, the usual one" },
            { value: "aes_ccm", label: "AES-CCM" },
          ]}
          value={mode}
          onchange={(next) => (mode = next)}
        />
      </Advanced>
    {/if}
  </fieldset>
  <p class="field-error" role="alert">{error}</p>
  <div class="actions">
    <Button type="submit" variant="primary" pending={saving}>
      Save password
    </Button>
    <Button onclick={() => onclose()} disabled={saving}>Cancel</Button>
  </div>
</form>
