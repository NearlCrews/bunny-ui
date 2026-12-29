<script lang="ts">
  import { shortTime } from "../../shared/format";
  import type { Publication } from "../../shared/publications-api";
  import type { VirtualNode } from "../../shared/virtual-nodes-api";
  import { turnOnSending } from "../../shared/sending";
  import Button from "../../ui/Button.svelte";
  import CopyButton from "../../ui/CopyButton.svelte";
  import LinkButton from "../../ui/LinkButton.svelte";
  import LinkRow from "../../ui/LinkRow.svelte";
  import Notice from "../../ui/Notice.svelte";
  import { nameLine } from "./publications";
  import SendingPaused from "../../ui/SendingPaused.svelte";
  import VirtualNodeDetails from "./VirtualNodeDetails.svelte";
  import {
    phoneAddresses,
    PHONE_HOME,
    problemText,
    stateLabel,
    type VirtualNodeAction,
  } from "./virtual-nodes";

  let {
    node,
    names,
    canChange,
    canEnable,
    showAddresses,
    paused = false,
    onrecheck,
    unsaved = false,
    disabled = false,
    onaction,
    onnavigate,
  }: {
    node: VirtualNode;
    /** The names in Tailscale of every virtual node. Null while they are unknown. */
    names: readonly Publication[] | null;
    canChange: boolean;
    canEnable: boolean;
    showAddresses: boolean;
    /** Nothing can be sent now, through any connection. */
    paused?: boolean;
    /** Read the state of sending again. */
    onrecheck: () => void;
    /** The form of this connection holds changes. */
    unsaved?: boolean;
    disabled?: boolean;
    onaction: (action: VirtualNodeAction) => void;
    onnavigate: (event: MouseEvent, href: string) => void;
  } = $props();
  const href = $derived(`${PHONE_HOME}/${node.id}`);
  const settings = $derived(node.settings);
  const sends = $derived(settings.can_send !== false);
  const status = $derived(node.status ?? {});
  const problem = $derived(problemText(node));
  const listening = $derived(status.state === "listening");
  const addresses = $derived(
    phoneAddresses(node, names ?? [], location.hostname).map(
      ({ host, port }) => ({
        host,
        address: `${host || "The address of this computer"}:${port}`,
      }),
    ),
  );
  const hint = $derived(canEnable ? undefined : "virtual-nodes-permission");
</script>

<div
  class="page-column virtual-node"
  data-virtual-node-state={status.state ?? "off"}
>
  <div>
    <strong>{stateLabel(node)}</strong>
    {#if problem}<p class="field-error">{problem}</p>{/if}
    {#if listening && !status.radio_ready}<p>
        The radio is not connected.
        {#if sends}Apps can read, but not send, until it returns.{/if}
      </p>{/if}
    {#if listening && !sends}<p>Apps can read, but not send.</p>{/if}
  </div>
  {#if listening}
    {#if !showAddresses}
      <p>Port {settings.port}. An administrator can see the address.</p>
    {:else if addresses.length}
      <p>
        In the Meshtastic app, connect over the network to {addresses.length > 1
          ? "one of these addresses"
          : "this address"}:
      </p>
      <ul class="phone-addresses">
        {#each addresses as { host, address } (address)}<li>
            <code class="phone-address">{address}</code>
            {#if host}<CopyButton text={address} what="Address">
                Copy <span class="sr-only">{address}</span>
              </CopyButton>{/if}
          </li>{/each}
      </ul>
      <p class="metadata">
        The Android app has a separate field for the port, after the colon.
      </p>
    {:else if !problem}
      <p>
        Only apps on the BunnyUI computer can connect. To use a phone, change
        the settings, and choose where it can connect from.
      </p>
    {/if}
  {/if}
  {#if listening && sends && paused}<SendingPaused
      consequence="Apps can only read."
      canTurnOn={canChange}
      onchanged={onrecheck}
      onturnon={() => turnOnSending(onrecheck)}
    />{/if}
  {#if node.administration_until}
    <Notice title="Apps can change radio settings">
      <p>Until {shortTime(node.administration_until, new Date(), true)}.</p>
      {#if canChange && settings.enabled}<Button
          {disabled}
          onclick={() => onaction("end")}
        >
          Refuse settings changes now
        </Button>{/if}
    </Notice>
  {/if}
  {#if canChange}
    <div class="actions">
      {#if settings.enabled}
        <Button {disabled} onclick={() => onaction("off")}>Turn off</Button>
      {:else}
        <Button
          variant="primary"
          disabled={disabled || !canEnable}
          aria-describedby={hint}
          onclick={() => onaction("on")}
        >
          Turn on
        </Button>
      {/if}
      <LinkButton
        href={`${href}/settings`}
        disabled={settings.enabled && !canEnable}
        describedby={hint}
        {onnavigate}
      >
        Change settings
      </LinkButton>
    </div>
    {#if unsaved}<p class="metadata">
        The settings have changes that are not saved.
      </p>{/if}
  {/if}
  <ul class="link-rows" aria-label="More about this connection">
    <LinkRow
      title="Tailscale name"
      detail={names
        ? nameLine(
            names,
            { id: node.id, on: settings.enabled === true },
            showAddresses,
          )
        : "Not known yet"}
      href={`${href}/name`}
      {onnavigate}
    />
  </ul>
  <VirtualNodeDetails
    {node}
    {canChange}
    {showAddresses}
    {disabled}
    {onaction}
  />
</div>
