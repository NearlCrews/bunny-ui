<script lang="ts">
  import { onMount } from "svelte";
  import type { Identity } from "../../shared/types";
  import LazyFeature from "../../ui/LazyFeature.svelte";
  const loadAuth = () => import("./AuthGate.svelte");

  let {
    username,
    onauthenticated,
  }: { username: string; onauthenticated: (identity: Identity) => void } =
    $props();
  let dialog: HTMLDialogElement;
  let closing = false;

  function reopenIfRequired(): void {
    if (closing || !dialog?.isConnected || dialog.open) return;
    dialog.showModal();
  }

  function handleAuthenticated(identity: Identity): void {
    closing = true;
    if (dialog?.open) dialog.close();
    onauthenticated(identity);
  }

  onMount(() => {
    if (!dialog.open) dialog.showModal();
    return () => {
      closing = true;
      if (dialog?.open) dialog.close();
    };
  });
</script>

<dialog
  class="session-dialog"
  bind:this={dialog}
  aria-label="Sign in to continue"
  oncancel={(event) => {
    event.preventDefault();
    queueMicrotask(reopenIfRequired);
  }}
  onclose={reopenIfRequired}
>
  <LazyFeature load={loadAuth} title="Sign in to continue">
    {#snippet children({ default: AuthGate })}<AuthGate
        mode="signin"
        expired
        initialUsername={username}
        onauthenticated={handleAuthenticated}
      />{/snippet}
  </LazyFeature>
</dialog>
