<script lang="ts">
  import { onMount } from "svelte";
  import { channelLabel } from "../../../shared/channel-names";
  import { commandCapabilities } from "../../../shared/command-reach";
  import type { NodeCommandCapabilities } from "../../../shared/command-api";
  import ConfirmDialog from "../../../ui/ConfirmDialog.svelte";
  import { PageRead } from "../radio/page-state.svelte";
  import { reasonWords } from "../radio/request-words";
  import {
    preferredRequestChannel,
    requestChannel,
    type RequestChannel,
  } from "../request-channel";

  let {
    target,
    initialSource,
    canManage,
    blocked,
    onexpired,
    onsend,
    oncancel,
  }: {
    target: string;
    initialSource: string;
    canManage: boolean;
    blocked: boolean;
    onexpired: () => void;
    onsend: (source: string, channel: RequestChannel, epoch: string) => void;
    oncancel: () => void;
  } = $props();
  const id = $props.id();
  const read = new PageRead(() => onexpired());
  let options = $state.raw<NodeCommandCapabilities | null>(null);
  let source = $state("");
  let draft = $state.raw<RequestChannel | null>(null);
  const eligible = $derived(
    options?.sources.filter(
      (item) =>
        item.ready &&
        item.channel_indices.length &&
        item.physical_id !== options?.native_id,
    ) ?? [],
  );
  const sender = $derived(
    eligible.find((item) => item.id === source) ??
      eligible.find((item) => item.id === initialSource) ??
      (eligible.length === 1 ? eligible[0] : undefined),
  );
  const channel = $derived(
    sender ? preferredRequestChannel(sender, draft) : null,
  );
  const unavailable = $derived(
    options?.reason
      ? `BunnyUI sent nothing. ${reasonWords(options.reason)}`
      : options && !eligible.length
        ? "None of your radios can use a channel for this."
        : "",
  );
  onMount(
    () =>
      void read.run(async (signal) => {
        const result = await commandCapabilities(target, signal);
        if (!signal.aborted) options = result;
      }),
  );
</script>

<ConfirmDialog
  open={true}
  title="Send a traceroute?"
  description={options?.mqtt_only
    ? "The request goes over MQTT and by radio. It uses airtime that everybody shares."
    : "The request goes by radio and uses airtime that everybody shares."}
  action="Send traceroute"
  variant="primary"
  pending={read.loading}
  canConfirm={!blocked && !unavailable && !!channel && !!sender}
  error={read.error ||
    unavailable ||
    (blocked ? "This view cannot send right now." : "")}
  onconfirm={() => {
    if (!blocked && !unavailable && sender && channel && options)
      onsend(sender.id, channel, options.epoch);
  }}
  {oncancel}
>
  {#if unavailable && canManage}
    <a class="text-link" href={`/sources/settings/${initialSource}`}>
      Open the settings of your radio
    </a>
  {/if}
  {#if eligible.length}
    <div class="ui-field">
      <label for={`${id}-sender`}>Sending radio</label>
      <select
        id={`${id}-sender`}
        aria-describedby={!sender ? `${id}-sender-hint` : undefined}
        bind:value={
          () => sender?.id ?? "",
          (value) => {
            source = value;
            draft = null;
          }
        }
      >
        {#if !sender}<option value="">Choose a radio</option>{/if}
        {#each eligible as option (option.id)}
          <option value={option.id}>{option.name}</option>
        {/each}
      </select>
      {#if !sender}<p id={`${id}-sender-hint`} class="field-hint">
          Choose the radio that sends the traceroute.
        </p>{/if}
    </div>
    {#if sender}
      <div class="ui-field">
        <label for={`${id}-channel`}>Channel</label>
        <select
          id={`${id}-channel`}
          bind:value={
            () => String(channel?.index ?? ""),
            (value) => {
              const index = Number(value);
              if (value !== "" && sender?.channel_indices.includes(index))
                draft = requestChannel(sender, index);
            }
          }
        >
          {#each sender.channel_indices as index (index)}
            <option value={String(index)}>
              {channelLabel(index, sender.channel_names)}
            </option>
          {/each}
        </select>
      </div>
    {/if}
  {/if}
</ConfirmDialog>
