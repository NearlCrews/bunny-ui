<script lang="ts">
  import { tick } from "svelte";
  import type { MessageReaction } from "../../shared/messages-api";
  import Button from "../../ui/Button.svelte";
  import {
    buildDeliveryTrace,
    deliveryNote,
    deliveryTone,
    getDeliveryContext,
    hasInlineDelivery,
    resolveDeliveryContext,
  } from "./delivery-trace";
  import DeliveryTrace from "./DeliveryTrace.svelte";
  import { onEscape } from "./labels";
  import MessageDrawer from "./MessageDrawer.svelte";
  import MessageIcon from "./MessageIcon.svelte";

  let {
    message,
    canceling = false,
    oncancel,
  }: {
    message: MessageReaction;
    canceling?: boolean;
    oncancel: (commandId: string) => void;
  } = $props();

  const ctx = getDeliveryContext();
  let traceOpen = $state(false);
  let warnOpen = $state(false);
  let traceWrap = $state<HTMLSpanElement>();
  let warnWrap = $state<HTMLSpanElement>();
  let traceCloseBtn = $state<HTMLButtonElement>();

  const delivery = $derived(message.delivery);
  const viewContext = $derived(resolveDeliveryContext(ctx));
  const showInline = $derived(
    Boolean(delivery && hasInlineDelivery(delivery.state)),
  );
  const tone = $derived(delivery ? deliveryTone(delivery.state) : "neutral");
  const note = $derived(showInline ? deliveryNote(message, viewContext) : "");
  const steps = $derived(
    showInline && traceOpen ? buildDeliveryTrace(message, viewContext) : [],
  );
  const canRetry = $derived(
    Boolean(
      showInline &&
      viewContext.canSend &&
      viewContext.onretry &&
      message.text !== null,
    ),
  );
  const safeRetry = $derived(
    canRetry &&
      Boolean(
        delivery && ["refused", "expired", "canceled"].includes(delivery.state),
      ),
  );
  const duplicateRetry = $derived(
    canRetry &&
      Boolean(
        delivery && ["no_confirmation", "unknown"].includes(delivery.state),
      ),
  );

  function closeTrace(): void {
    traceOpen = false;
    void tick().then(() => {
      traceWrap?.querySelector("button")?.focus();
    });
  }

  function closeWarn(): void {
    warnOpen = false;
    void tick().then(() => {
      warnWrap?.querySelector("button")?.focus();
    });
  }
</script>

{#if delivery && showInline}
  <div class={["message-delivery", `is-${tone}`]}>
    {#if note}
      <p class="message-delivery-note">
        {#if tone === "danger" || tone === "attention"}
          <MessageIcon name="alert" size="small" />
        {:else if delivery.state === "waiting"}
          <MessageIcon name="clock" size="small" />
        {/if}
        <span>{note}</span>
      </p>
    {/if}

    <div class="message-delivery-actions">
      {#if safeRetry}
        <Button
          variant="secondary"
          onclick={() => viewContext.onretry?.(message, "safe")}
        >
          Edit and send again
        </Button>
      {:else if duplicateRetry}
        <span bind:this={warnWrap}>
          <Button
            variant="secondary"
            aria-expanded={warnOpen}
            onclick={() => (warnOpen = !warnOpen)}
          >
            Send again as new
          </Button>
        </span>
      {/if}
      {#if delivery.can_cancel}
        <Button
          variant="quiet"
          pending={canceling}
          onclick={() => oncancel(delivery.command_id)}
        >
          Cancel
        </Button>
      {/if}
      <span bind:this={traceWrap}>
        <Button
          variant="quiet"
          aria-expanded={traceOpen}
          onclick={() => {
            traceOpen = !traceOpen;
            if (traceOpen) void tick().then(() => traceCloseBtn?.focus());
          }}
        >
          {traceOpen ? "Hide details" : "What happened"}
        </Button>
      </span>
    </div>

    {#if warnOpen && duplicateRetry}
      <!-- svelte-ignore a11y_no_noninteractive_element_interactions (Escape closes warning) -->
      <div
        class="message-duplicate-warn"
        role="region"
        aria-label="Duplicate message warning"
        onkeydown={onEscape(closeWarn)}
      >
        <p class="message-duplicate-text">
          <MessageIcon name="alert" size="small" />
          <span>
            {viewContext.target} may already have received this. Sending again transmits
            a second message.
          </span>
        </p>
        <div class="message-delivery-actions">
          <Button
            variant="secondary"
            onclick={() => {
              warnOpen = false;
              viewContext.onretry?.(message, "duplicate");
            }}
          >
            Edit and send again
          </Button>
          <Button variant="quiet" onclick={closeWarn}>Keep as is</Button>
        </div>
      </div>
    {/if}

    {#if traceOpen}
      <MessageDrawer
        label="What happened"
        title="What happened"
        closeLabel="Hide details"
        bind:closeBtn={traceCloseBtn}
        onclose={closeTrace}
      >
        <DeliveryTrace {steps} />
      </MessageDrawer>
    {/if}
  </div>
{/if}
