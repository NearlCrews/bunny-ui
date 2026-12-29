<script lang="ts">
  import { tick } from "svelte";
  import { pageHeading, restoreLostFocus } from "../shared/focus";
  import Button from "./Button.svelte";
  import ConfirmDialog from "./ConfirmDialog.svelte";
  import Notice from "./Notice.svelte";

  let {
    consequence = "BunnyUI sends nothing now.",
    canTurnOn,
    focusAfter = pageHeading,
    onchanged,
    onturnon,
  }: {
    /** What does not work on this page because of the pause. */
    consequence?: string;
    canTurnOn: boolean;
    /** Gets the focus when sending is on, because this notice then goes away. */
    focusAfter?: () => HTMLElement | null | undefined;
    /** Read again what this page knows about the pause. */
    onchanged: () => void;
    /** Empty when sending is on, a sentence when it failed, `null` when signed out. */
    onturnon: () => Promise<string | null>;
  } = $props();

  let asking = $state(false);
  let pending = $state(false);
  let error = $state("");
  let on = false;

  async function turnOn(): Promise<void> {
    if (pending) return;
    pending = true;
    error = "";
    const target = focusAfter;
    const answer = await onturnon();
    pending = false;
    if (answer) {
      error = answer;
      return;
    }
    asking = false;
    if (answer === null) return;
    on = true;
    onchanged();
    // A page that removes this notice at once also removes its dialog.
    await tick();
    restoreLostFocus([target]);
  }
</script>

<Notice title="All sending is paused">
  <p>
    {consequence}
    {#if !canTurnOn}An administrator can turn it on.{/if}
  </p>
  {#if canTurnOn}<Button
      onclick={() => {
        error = "";
        asking = true;
      }}
    >
      Turn on sending
    </Button>{/if}
</Notice>
<ConfirmDialog
  open={canTurnOn && asking}
  title="Turn on all sending?"
  description="People, phone apps, and rules can then send with your radios. Whatever is waiting may go out too, also from other people."
  action="Turn on sending"
  variant="primary"
  pendingLabel="Turning on…"
  {pending}
  {error}
  focusTarget={() => (on ? focusAfter() : null)}
  focusFallback={focusAfter}
  onconfirm={() => void turnOn()}
  oncancel={() => (asking = false)}
/>
