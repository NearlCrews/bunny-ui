<script lang="ts">
  import { tick } from "svelte";
  import { clockTime } from "../../shared/format";
  import type { MessageReaction } from "../../shared/messages-api";
  import Button from "../../ui/Button.svelte";
  import {
    buildDeliveryTrace,
    deliveryNote,
    deliveryTone,
    getDeliveryContext,
  } from "./delivery-trace";
  import { onEscape } from "./labels";
  import MessageDrawer from "./MessageDrawer.svelte";
  import MessageIcon from "./MessageIcon.svelte";

  let {
    message,
    canCancel: _canCancel = false,
    canceling = false,
    oncancel,
  }: {
    message: MessageReaction;
    canCancel?: boolean;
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
  const viewContext = $derived({
    kind: ctx?.kind ?? ("direct" as const),
    target: ctx?.target ?? "The other radio",
    now: ctx?.now ?? new Date(),
    radioName: (id: string) => ctx?.radioName(id) ?? "the radio",
    gatewayName: ctx?.gatewayName,
  });
  const tone = $derived(delivery ? deliveryTone(delivery.state) : "neutral");
  const note = $derived(delivery ? deliveryNote(message, viewContext) : "");
  const steps = $derived(
    delivery && traceOpen ? buildDeliveryTrace(message, viewContext) : [],
  );
  const canRetry = $derived(
    Boolean(delivery && ctx?.canSend && ctx?.onretry && message.text !== null),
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

{#if delivery}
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
          onclick={() => ctx?.onretry?.(message, "safe")}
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
              ctx?.onretry?.(message, "duplicate");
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
        <ol class="delivery-trace">
          {#each steps as step, index (index)}
            <li
              class={[
                "delivery-trace-step",
                step.tone ? `is-${step.tone}` : "",
              ]}
            >
              <div class="delivery-trace-head">
                <strong>{step.title}</strong>
                {#if step.at}
                  <time class="metadata" datetime={step.at}>
                    {clockTime(step.at)}
                  </time>
                {/if}
              </div>
              {#if step.detail}
                <p class="metadata">{step.detail}</p>
              {/if}
              {#if step.code}
                <p class="delivery-trace-code">
                  <code>code: {step.code}</code>
                </p>
              {/if}
            </li>
          {/each}
        </ol>
      </MessageDrawer>
    {/if}
  </div>
{/if}
