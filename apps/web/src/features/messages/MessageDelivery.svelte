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

  const view = $derived.by(() => {
    const delivery = message.delivery;
    if (!delivery || !hasInlineDelivery(delivery.state)) return null;
    const context = resolveDeliveryContext(ctx);
    const canRetry = Boolean(
      context.canSend && context.onretry && message.text !== null,
    );
    const retry: "safe" | "duplicate" | null = !canRetry
      ? null
      : ["refused", "expired", "canceled"].includes(delivery.state)
        ? "safe"
        : ["no_confirmation", "unknown"].includes(delivery.state)
          ? "duplicate"
          : null;
    return {
      delivery,
      context,
      tone: deliveryTone(delivery.state),
      note: deliveryNote(message, context),
      retry,
      steps: traceOpen ? buildDeliveryTrace(message, context) : [],
    };
  });

  function close(kind: "trace" | "warn"): void {
    if (kind === "trace") traceOpen = false;
    else warnOpen = false;
    void tick().then(() => {
      (kind === "trace" ? traceWrap : warnWrap)
        ?.querySelector("button")
        ?.focus();
    });
  }
</script>

{#if view}
  <div class={["message-delivery", `is-${view.tone}`]}>
    {#if view.note}
      <p class="message-delivery-note">
        {#if view.tone !== "neutral"}
          <MessageIcon name="alert" size="small" />
        {:else if view.delivery.state === "waiting"}
          <MessageIcon name="clock" size="small" />
        {/if}
        <span>{view.note}</span>
      </p>
    {/if}

    <div class="message-delivery-actions">
      {#if view.retry === "safe"}
        <Button
          variant="secondary"
          onclick={() => view.context.onretry?.(message, "safe")}
        >
          Edit and send again
        </Button>
      {:else if view.retry === "duplicate"}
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
      {#if view.delivery.can_cancel}
        <Button
          variant="quiet"
          pending={canceling}
          onclick={() => oncancel(view.delivery.command_id)}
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

    {#if warnOpen && view.retry === "duplicate"}
      <!-- svelte-ignore a11y_no_noninteractive_element_interactions (Escape closes warning) -->
      <div
        class="message-duplicate-warn"
        role="region"
        aria-label="Duplicate message warning"
        onkeydown={onEscape(() => close("warn"))}
      >
        <p class="message-duplicate-text">
          <MessageIcon name="alert" size="small" />
          <span>
            {view.context.target} may already have received this. Sending again transmits
            a second message.
          </span>
        </p>
        <div class="message-delivery-actions">
          <Button
            variant="secondary"
            onclick={() => {
              warnOpen = false;
              view.context.onretry?.(message, "duplicate");
            }}
          >
            Edit and send again
          </Button>
          <Button variant="quiet" onclick={() => close("warn")}>
            Keep as is
          </Button>
        </div>
      </div>
    {/if}

    {#if traceOpen}
      <MessageDrawer
        label="What happened"
        title="What happened"
        closeLabel="Hide details"
        bind:closeBtn={traceCloseBtn}
        onclose={() => close("trace")}
      >
        <DeliveryTrace steps={view.steps} />
      </MessageDrawer>
    {/if}
  </div>
{/if}
