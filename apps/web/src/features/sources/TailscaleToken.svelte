<script lang="ts">
  import { onDestroy, tick } from "svelte";
  import {
    ApiError,
    errorMessage,
    isUnauthorized,
    mayHaveArrived,
    type MutationKey,
  } from "../../shared/api";
  import { pageHeading } from "../../shared/focus";
  import { focusInvalidControl } from "../../shared/form-validation";
  import {
    type AccessKey,
    publicationsApi,
  } from "../../shared/publications-api";
  import Button from "../../ui/Button.svelte";
  import ConfirmDialog from "../../ui/ConfirmDialog.svelte";
  import FactGrid from "../../ui/FactGrid.svelte";
  import Field from "../../ui/Field.svelte";
  import { tokenFacts, tokenProblem } from "./publications";

  let {
    token,
    keys,
    onchanged,
  }: {
    token: AccessKey;
    keys: MutationKey;
    /** Without a value, the stored state must be read again. */
    onchanged: (next?: AccessKey) => void;
  } = $props();
  let value = $state("");
  let fieldError = $state("");
  let error = $state("");
  let status = $state("");
  let working = $state(false);
  let deleting = $state(false);
  let form: HTMLFormElement | undefined;
  const problem = $derived(tokenProblem(token, Date.now()));
  let left = false;
  let retry: { signature: string; revision: number } | undefined;
  onDestroy(() => {
    left = true;
  });

  async function run(
    work: () => Promise<AccessKey>,
    done: string,
  ): Promise<void> {
    if (working) return;
    working = true;
    error = status = "";
    try {
      const next = await work();
      if (left) return;
      retry = undefined;
      keys.reset();
      onchanged(next);
      status = done;
      deleting = false;
    } catch (failure) {
      if (left) return;
      if (!mayHaveArrived(failure)) retry = undefined;
      if (isUnauthorized(failure)) return;
      error = errorMessage(failure);
      if (failure instanceof ApiError) onchanged();
    } finally {
      // The token does not stay on the page, whatever the answer was.
      if (!left) {
        value = "";
        working = false;
      }
    }
  }

  async function save(): Promise<void> {
    const key = value.trim();
    fieldError = /^tskey-api-\w+-\w+$/.test(key)
      ? ""
      : "Enter an API access token from Tailscale. It starts with tskey-api-.";
    if (fieldError) {
      await tick();
      focusInvalidControl(form);
      return;
    }
    await run(async () => {
      const hash = await crypto.subtle.digest(
        "SHA-256",
        new TextEncoder().encode(key),
      );
      const signature = Array.from(new Uint8Array(hash)).join(",");
      // The same token retries the same revision even if the stored state was read again.
      const revision =
        retry?.signature === signature ? retry.revision : (token.revision ?? 0);
      retry = { signature, revision };
      return publicationsApi.storeToken(
        { key, revision },
        keys.forBody([signature, revision]),
      );
    }, "Token saved. BunnyUI is checking it with Tailscale.");
  }

  const remove = (): Promise<void> => {
    const revision = token.revision ?? 0;
    return run(
      () =>
        publicationsApi.deleteToken(
          revision,
          keys.forBody(["delete", revision]),
        ),
      "Token deleted.",
    );
  };
</script>

<p>
  This token is a password that lets BunnyUI add and delete names in your
  Tailscale account. Names that already work do not need it. Create one on the
  <a
    href="https://console.tailscale.com/admin/settings/keys"
    target="_blank"
    rel="noreferrer"
  >
    Keys page of the Tailscale console
  </a>, under API access tokens.
</p>
{#if problem}<p class="field-error">{problem}</p>{/if}
<FactGrid facts={tokenFacts(token)} />
<p class="action-status" role="status">{status}</p>
<p class="field-error" role="alert">{deleting ? "" : error}</p>
<form
  class="page-column"
  novalidate
  bind:this={form}
  onsubmit={(event) => {
    event.preventDefault();
    void save();
  }}
>
  <Field
    id="tailscale-token"
    label={token.stored ? "New API access token" : "API access token"}
    type="password"
    autocomplete="off"
    bind:value
    required
    hint="It can do everything that your Tailscale account can, for up to 90 days. BunnyUI never shows it again."
    error={fieldError}
  />
  <div class="actions">
    <Button type="submit" variant="primary" pending={working}>
      {working ? "Saving…" : "Save token"}
    </Button>
  </div>
</form>
{#if token.stored}<div class="actions">
    <Button
      variant="danger"
      disabled={working}
      onclick={() => {
        error = status = "";
        deleting = true;
      }}
    >
      Delete token
    </Button>
  </div>{/if}

<ConfirmDialog
  open={deleting}
  title="Delete the Tailscale token?"
  description="Existing names keep working. BunnyUI cannot add a name until you save another token, and a deleted name leaves its device in Tailscale. This does not revoke the token in Tailscale."
  action="Delete token"
  pending={working}
  {error}
  focusFallback={pageHeading}
  onconfirm={() => void remove()}
  oncancel={() => {
    error = "";
    deleting = false;
  }}
/>
