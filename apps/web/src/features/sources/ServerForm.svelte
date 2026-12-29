<script lang="ts">
  import { type ComponentProps, onDestroy, untrack } from "svelte";

  import type { MqttSource } from "../../shared/sources-api";
  import Field from "../../ui/Field.svelte";
  import PortAndEncryption from "./PortAndEncryption.svelte";
  import { serverBody, serverDraft, serverProblems } from "./server-form";
  import type { Problems } from "./source-errors";
  import SourceForm from "./SourceForm.svelte";

  let {
    source,
    networks,
    ...rest
  }: { source: MqttSource | null } & Pick<
    ComponentProps<typeof SourceForm>,
    "networks" | "oncreatednetwork" | "onsaved" | "onclose"
  > = $props();

  let draft = $state(untrack(() => serverDraft(source, networks)));

  let sent = false;
  /** A refused request had a sign-in, which is no longer on the page. */
  let cleared = $state(false);
  let without = $state(false);

  function forget(): void {
    sent = Boolean(draft.username || draft.password);
    draft.username = draft.password = "";
    cleared = false;
  }

  function problems(): Problems {
    const found = serverProblems(draft);
    return cleared && !without && !draft.username && !draft.password
      ? {
          ...found,
          username:
            "Enter the username and the password again. BunnyUI removed them from this page.",
        }
      : found;
  }
  onDestroy(forget);
</script>

<SourceForm
  title={source ? "Change settings" : "Custom MQTT server"}
  kind="server"
  {source}
  {networks}
  bind:draft
  more="Advanced: sign-in, encryption, mesh group, and limit"
  check={problems}
  body={() => serverBody(draft, source)}
  onsent={forget}
  onrefused={() => {
    if (!sent) return;
    cleared = true;
    without = false;
  }}
  {...rest}
>
  {#snippet children(problems)}
    <Field
      id="server-address"
      label="Server"
      hint="Its name, such as mqtt.example.org"
      bind:value={draft.hostname}
      required
      maxlength={253}
      autocomplete="off"
      error={problems.hostname}
    />
    <div class="ui-field">
      <label for="server-topics">Topics</label><textarea
        id="server-topics"
        rows="3"
        required
        maxlength={4112}
        bind:value={draft.topics}
        aria-invalid={problems.topics ? "true" : undefined}
        aria-describedby="server-topics-hint server-topics-error"></textarea>
      <p class="field-hint" id="server-topics-hint">
        What to read from the server, one per line, with everything below it.
        For Meshtastic, such as msh/US/MI. To read messages, also save the
        password of their channel.
      </p>
      <p class="field-error" id="server-topics-error">
        {problems.topics ?? ""}
      </p>
    </div>
  {/snippet}
  {#snippet advanced(problems)}
    <Field
      id="server-username"
      label="Username"
      hint={source?.credentials_set
        ? "Leave both empty to keep the saved ones. After a change of the server, port, or encryption, enter them again."
        : "Leave both empty if the server asks for none."}
      bind:value={draft.username}
      autocomplete="off"
      error={problems.username}
    />
    <Field
      id="server-password"
      label="Password"
      type="password"
      bind:value={draft.password}
      maxlength={4096}
      autocomplete="new-password"
    />
    {#if cleared && !draft.username && !draft.password}<p class="field-hint">
        Nothing was saved. The username and the password are no longer on this
        page.
      </p>
      <label class="ui-check">
        <input type="checkbox" bind:checked={without} />
        {source?.credentials_set
          ? "Keep the saved sign-in"
          : "Save without a sign-in"}
      </label>{/if}
    <PortAndEncryption
      id="server-port"
      label="Encrypt the connection"
      bind:port={draft.port}
      bind:encrypted={draft.encrypted}
      error={problems.port}
    />
    <Field
      id="source-limit"
      label="Most reports to store each second"
      hint="One radio hears about 1 each second at most. BunnyUI drops and counts what is over the limit. Keep 100, unless the page of this connection shows dropped reports."
      bind:value={draft.perSecond}
      maxlength={4}
      error={problems.perSecond}
    />
  {/snippet}
</SourceForm>
