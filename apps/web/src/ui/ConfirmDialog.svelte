<script lang="ts">
  import { type Snippet, tick } from "svelte";
  import { canHoldFocus } from "../shared/focus";
  import Button from "./Button.svelte";
  let {
    open,
    title,
    description,
    action = "Confirm",
    variant = "danger",
    pending = false,
    canConfirm = true,
    pendingLabel = "Working…",
    error = "",
    focusTarget,
    focusFallback,
    focusPending = false,
    onconfirm,
    oncancel,
    children,
  }: {
    open: boolean;
    title: string;
    description: string;
    action?: string;
    variant?: "primary" | "danger";
    pending?: boolean;
    canConfirm?: boolean;
    pendingLabel?: string;
    error?: string;
    /** Finds the current opener, which a remount can replace with a new element. */
    focusTarget?: () => HTMLElement | null | undefined;
    /** Gets focus when the control that opened the dialog cannot take it back. */
    focusFallback?: () => HTMLElement | null | undefined;
    /** A read is running that can make the opener usable again when it ends. */
    focusPending?: boolean;
    onconfirm: () => void;
    oncancel: () => void;
    /** Facts that the person needs in order to decide. */
    children?: Snippet;
  } = $props();
  const id = $props.id();
  let dialog: HTMLDialogElement;
  /** The text stays in place while the dialog closes. */
  let text = $state.raw({ title: "", description: "", action: "" });
  let kind = $state<typeof variant>("primary");
  $effect.pre(() => {
    if (!open) return;
    text = { title, description, action };
    kind = variant;
  });
  let opener: Element | null = null;
  let shown = false;
  /** The element that holds focus until the parent's read ends. */
  let waiting = $state.raw<{
    holder: Element;
    origin: Element | null;
  } | null>(null);

  function moveFocus(target: Element | null | undefined): boolean {
    if (!canHoldFocus(target)) return false;
    target.focus({ preventScroll: true });
    return document.activeElement === target;
  }

  /**
   * The browser restores focus while the dialog closes, which fails when the
   * opener is disabled or was replaced. Try again after the page updates, but
   * never take focus from another usable control that already has it.
   */
  async function restoreFocus(origin: Element | null): Promise<void> {
    await tick();
    const active = document.activeElement;
    if (
      !dialog?.isConnected ||
      open ||
      (active !== origin && canHoldFocus(active))
    )
      return;
    if (moveFocus(focusTarget?.())) return;
    const holder = [origin, focusFallback?.()].find((item) => moveFocus(item));
    if (holder && focusPending) waiting = { holder, origin };
  }

  // Finish the return when the read ends, unless focus has left the holder.
  $effect(() => {
    if (!waiting) return;
    const { holder, origin } = waiting;
    if (!focusPending) {
      waiting = null;
      if (document.activeElement === holder && !moveFocus(focusTarget?.()))
        moveFocus(origin);
      return;
    }
    const stop = (): void => {
      // A window that loses focus keeps its active element.
      if (document.activeElement !== holder) waiting = null;
    };
    holder.addEventListener("blur", stop);
    return () => {
      holder.removeEventListener("blur", stop);
    };
  });

  $effect(() => {
    if (!dialog) return;
    if (open) {
      if (dialog.open) return;
      opener = document.activeElement;
      shown = true;
      dialog.showModal();
      // Start with the question when the consequences and the actions cannot
      // fit together. Enter on the heading or on Cancel makes no change.
      if (dialog.scrollHeight > dialog.clientHeight) {
        dialog.scrollTop = 0;
        dialog.querySelector("h2")?.focus({ preventScroll: true });
      } else {
        dialog
          .querySelector<HTMLElement>(":scope > .actions > :last-child")
          ?.focus();
      }
      return;
    }
    if (dialog.open) dialog.close();
    if (!shown) return;
    shown = false;
    const origin = opener;
    opener = null;
    void restoreFocus(origin);
  });
</script>

<dialog
  bind:this={dialog}
  aria-labelledby={`${id}-title`}
  aria-describedby={`${id}-description`}
  oncancel={(event) => {
    event.preventDefault();
    if (!pending) oncancel();
  }}
>
  <h2 id={`${id}-title`} tabindex="-1">{text.title}</h2>
  <p id={`${id}-description`}>{text.description}</p>
  {@render children?.()}
  <p class="field-error" role="status">{error}</p>
  <div class="actions">
    <Button variant={kind} {pending} disabled={!canConfirm} onclick={onconfirm}>
      {pending ? pendingLabel : text.action}
    </Button><Button onclick={oncancel} disabled={pending}>Cancel</Button>
  </div>
</dialog>
