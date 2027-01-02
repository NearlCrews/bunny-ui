<script lang="ts">
  import { onMount } from "svelte";
  import { errorMessage } from "../../shared/api";
  import { restoreFocusToHeading } from "../../shared/focus";
  import { startPolling } from "../../shared/poll";
  import { type WebName, webNameApi } from "../../shared/web-name-api";
  import Button from "../../ui/Button.svelte";
  import ConfirmDialog from "../../ui/ConfirmDialog.svelte";
  import CopyButton from "../../ui/CopyButton.svelte";
  import Field from "../../ui/Field.svelte";
  import CommandText from "./CommandText.svelte";

  let {
    webName = $bindable(),
  }: {
    /** The shell shows a badge from the same state. */
    webName: WebName | null;
  } = $props();

  let working = $state(false);
  let error = $state("");
  let asking = $state(false);
  // A read with the same name keeps what the person types.
  const stored = $derived(webName?.label ?? "");
  let label = $derived(stored);
  const title = $derived(webName?.title ?? "Other devices");
  const step = $derived(webName?.step);
  const ready = $derived(step === "ready");
  const begins = $derived(step === "new" || step === "again");

  async function call(action: () => Promise<WebName>): Promise<void> {
    working = true;
    error = "";
    try {
      webName = await action();
    } catch (failure) {
      error = errorMessage(failure);
    }
    working = asking = false;
  }

  // A new step can take away the control that had the focus.
  $effect(() => {
    void title;
    void restoreFocusToHeading();
  });

  const revision = (): number => webName?.revision ?? 0;
  const remove = (): void => void call(() => webNameApi.remove(revision()));

  // Approval, a setting at Tailscale, and the end of a sign-in come from elsewhere.
  onMount(() =>
    startPolling(async () => {
      try {
        const next = await webNameApi.state();
        if (!webName) error = "";
        // An answer from before a change says nothing about it.
        if (!working) webName = next;
        return "again";
      } catch (failure) {
        if (!webName) error = errorMessage(failure);
        return "failed";
      }
    }, 2_000),
  );
</script>

<div class="page-column page-parts">
  <h1 id="page-heading" tabindex="-1">{title}</h1>
  {#if webName?.address}
    <code class="published-address">{webName.address}</code>
    <div>
      <CopyButton text={webName.address} what="Address">
        Copy address
      </CopyButton>
    </div>
    <img
      class="qr-code"
      src={`/api/v1/web-name/qr?${revision()}`}
      alt="QR code of the address"
    />
  {/if}
  <div class="page-column" role="status">
    {#each webName?.paragraphs ?? ["Loading…"] as text (text)}<p>
        {text}
      </p>{/each}
  </div>
  {#if webName?.command}<CommandText command={webName.command} />{/if}
  {#if webName?.link}
    <div>
      <a
        class={[
          "ui-button",
          ready && !webName.notice ? "button-secondary" : "button-primary",
        ]}
        href={webName.link.url}
        target="_blank"
        rel="noreferrer"
      >
        {webName.link.text}
      </a>
    </div>
  {/if}
  <p class="field-error" role="alert">{error}</p>
  {#if begins || ready}
    <form
      class="page-column"
      onsubmit={(event) => {
        event.preventDefault();
        void call(() =>
          webNameApi.save({ revision: revision(), label, sign_in: begins }),
        );
      }}
    >
      <Field
        id="web-name"
        label="Name in Tailscale"
        bind:value={label}
        maxlength={40}
        hint={ready ? "With a new name, the old address stops working." : ""}
      />
      <div>
        <Button
          type="submit"
          variant={begins ? "primary" : "secondary"}
          disabled={working || (ready && label === stored)}
        >
          {begins ? "Continue with Tailscale" : "Change name"}
        </Button>
      </div>
    </form>
  {/if}
  {#if revision() && step !== "leave"}
    <div>
      <Button
        disabled={working}
        onclick={() => (webName?.fresh ? remove() : (asking = true))}
      >
        {webName?.fresh ? "Cancel" : "Remove from Tailscale"}
      </Button>
    </div>
  {/if}
</div>

<ConfirmDialog
  open={asking}
  title={`Remove ${stored} from Tailscale?`}
  description="Your devices and the Meshtastic app lose the address. BunnyUI still opens on its own computer. Also delete the old entry under Machines at Tailscale."
  action="Remove"
  pending={working}
  onconfirm={remove}
  oncancel={() => (asking = false)}
/>
