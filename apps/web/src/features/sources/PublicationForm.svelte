<script lang="ts">
  import { tick } from "svelte";
  import {
    ApiError,
    errorMessage,
    isUnauthorized,
    type MutationKey,
  } from "../../shared/api";
  import { focusInvalidControl } from "../../shared/form-validation";
  import { pluralize } from "../../shared/format";
  import {
    type AccessKey,
    type Publication,
    publicationsApi,
  } from "../../shared/publications-api";
  import type { VirtualNode } from "../../shared/virtual-nodes-api";
  import Button from "../../ui/Button.svelte";
  import Field from "../../ui/Field.svelte";
  import Notice from "../../ui/Notice.svelte";
  import { labelError, nameChange, tokenUsable } from "./publications";
  import { PHONE_HOME } from "./virtual-nodes";

  let {
    node,
    names,
    token,
    radio,
    label = $bindable(),
    keys,
    onadded,
    onstale,
    onclose,
    onnavigate,
  }: {
    node: VirtualNode;
    names: readonly Publication[];
    token: AccessKey | null;
    radio: string;
    /** It stays while the person adds a token on its page. */
    label: string;
    keys: MutationKey;
    onadded: (name: Publication, text: string) => void;
    /** The page shows old names. */
    onstale: () => void;
    onclose: () => void;
    onnavigate: (event: MouseEvent, href: string) => void;
  } = $props();
  const change = $derived(nameChange(names, node.id));
  const current = $derived(change.current);
  const connected = $derived(current?.status?.sessions ?? 0);
  const sends = $derived(node.settings.can_send !== false);
  let fieldError = $state("");
  let error = $state("");
  let working = $state(false);
  let form = $state<HTMLFormElement>();

  async function add(): Promise<void> {
    if (working) return;
    fieldError = labelError(label);
    if (fieldError) {
      await tick();
      focusInvalidControl(form);
      return;
    }
    const body = {
      virtual_node_id: node.id,
      label: label.trim().toLowerCase(),
      replaces_id: current?.id ?? null,
    };
    working = true;
    error = "";
    try {
      onadded(
        await publicationsApi.create(body, keys.forBody(body)),
        `${body.label} added. BunnyUI is connecting it to Tailscale.`,
      );
    } catch (failure) {
      if (isUnauthorized(failure)) return;
      error = errorMessage(failure);
      // The next try starts from what is stored now.
      if (failure instanceof ApiError) onstale();
    } finally {
      working = false;
    }
  }
</script>

{#if change.next && !working}
  <p>The name is changing already. Finish that change, or undo it, first.</p>
{:else if !node.settings.enabled && !current}
  <p>Turn the connection on to give it a name in Tailscale.</p>
{:else}
  <form
    class="page-column"
    novalidate
    bind:this={form}
    onsubmit={(event) => {
      event.preventDefault();
      void add();
    }}
  >
    <Field
      id="publication-label"
      label={current ? "New name" : "Name"}
      bind:value={label}
      required
      maxlength={40}
      hint="The app then connects to its MagicDNS name, such as roof.example.ts.net."
      error={fieldError}
    />
    {#if current}<p>
        {current.label} keeps working until you delete it.
        {connected
          ? `${pluralize(connected, "app")} connected now.`
          : "No app is connected now."}
      </p>{/if}
    <Notice title="No password protects it">
      Every person and device that your Tailscale rules allow can connect to
      port 4403. They can read the messages of {radio}{sends
        ? ", send as it,"
        : ""} and receive the channel passwords. BunnyUI cannot read those rules.
    </Notice>
    {#if !tokenUsable(token)}
      {const href = `${PHONE_HOME}/token`}
      <p>
        The name works only after you save a
        <a {href} onclick={(event) => onnavigate(event, href)}>
          Tailscale token
        </a>.
      </p>
    {/if}
    <p class="field-error" role="alert">{error}</p>
    <div class="actions">
      <Button type="submit" variant="primary" pending={working}>
        {working ? "Adding…" : "Add name"}
      </Button>
      <Button onclick={onclose} disabled={working}>Cancel</Button>
    </div>
  </form>
{/if}
