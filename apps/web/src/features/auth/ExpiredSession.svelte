<script lang="ts">
  import { onMount } from "svelte";
  import type { Identity } from "../../shared/types";
  import AuthGate from "./AuthGate.svelte";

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
  aria-labelledby="auth-heading"
  oncancel={(event) => {
    event.preventDefault();
    queueMicrotask(reopenIfRequired);
  }}
  onclose={reopenIfRequired}
>
  <AuthGate
    mode="signin"
    expired
    initialUsername={username}
    onauthenticated={handleAuthenticated}
  />
</dialog>
