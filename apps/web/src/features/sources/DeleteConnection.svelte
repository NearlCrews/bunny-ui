<script lang="ts">
  import { onDestroy } from "svelte";
  import {
    isRevisionConflict,
    mayHaveArrived,
    MutationKey,
  } from "../../shared/api";
  import { pageHeading } from "../../shared/focus";
  import { sourcesApi } from "../../shared/sources-api";
  import Button from "../../ui/Button.svelte";
  import ConfirmDialog from "../../ui/ConfirmDialog.svelte";
  import { sourceError } from "./source-errors";

  let {
    id,
    revision,
    name,
    what,
    disabled,
    ondeleted,
    onstale,
  }: {
    id: string;
    revision: number;
    name: string;
    what: "radio" | "server";
    disabled: boolean;
    ondeleted: (id: string) => void;
    /** The page shows old settings. */
    onstale: () => void;
  } = $props();

  let asking = $state(false);
  let pending = $state(false);
  let error = $state("");
  const mutation = new MutationKey();
  /** The request that got no answer. Only the same one again is sure to work. */
  let sent: { id: string; revision: number } | null = null;
  const controller = new AbortController();
  onDestroy(() => controller.abort());

  async function remove(): Promise<void> {
    if (pending) return;
    pending = true;
    error = "";
    const target = sent ?? { id, revision };
    try {
      await sourcesApi.deleteSource(
        target.id,
        target.revision,
        mutation.forBody(target),
        controller.signal,
      );
      if (controller.signal.aborted) return;
      asking = false;
      ondeleted(target.id);
    } catch (failure) {
      if (controller.signal.aborted) return;
      sent = mayHaveArrived(failure) ? target : null;
      if (sent) error = "BunnyUI could not confirm this. Try again.";
      else if (isRevisionConflict(failure)) {
        error = "Someone else changed this connection. Try again.";
        onstale();
      } else error = sourceError(failure);
    } finally {
      if (!controller.signal.aborted) pending = false;
    }
  }
</script>

<Button
  variant="danger"
  {disabled}
  onclick={() => {
    error = "";
    asking = true;
  }}
>
  Delete connection
</Button>
<ConfirmDialog
  open={asking}
  title={`Delete ${name}?`}
  description={`BunnyUI stops listening to this ${what} and forgets ${what === "server" ? "its settings and its sign-in" : "its settings. The radio itself does not change"}. What it already heard stays for now and expires as usual. Rules that need this connection stop working.`}
  action="Delete connection"
  pendingLabel="Deleting…"
  {pending}
  {error}
  focusFallback={pageHeading}
  onconfirm={() => void remove()}
  oncancel={() => {
    asking = false;
  }}
/>
