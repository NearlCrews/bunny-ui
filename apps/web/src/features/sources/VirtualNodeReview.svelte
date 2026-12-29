<script lang="ts">
  import { pageHeading } from "../../shared/focus";
  import type { Publication } from "../../shared/publications-api";
  import type { VirtualNode } from "../../shared/virtual-nodes-api";
  import ConfirmDialog from "../../ui/ConfirmDialog.svelte";
  import { reach, type VirtualNodeAction } from "./virtual-nodes";

  let {
    asked,
    names,
    radio,
    pending,
    error,
    onconfirm,
    oncancel,
  }: {
    asked: { action: VirtualNodeAction; node: VirtualNode } | null;
    /** Null while nobody could read them. */
    names: readonly Publication[] | null;
    /** The name of the radio that apps use. */
    radio: string;
    pending: boolean;
    error: string;
    onconfirm: () => void;
    oncancel: () => void;
  } = $props();

  const dialog = $derived.by(() => {
    if (!asked) return null;
    const { action, node } = asked;
    const { name, target_node_id: target } = node.settings;
    if (action === "on") {
      const send = node.settings.can_send !== false;
      const reads = target
        ? `direct messages between ${radio} and ${target}`
        : `the messages of ${radio}`;
      const sends = target
        ? `, can send messages and requests to ${target} as ${radio},`
        : `, can send as ${radio},`;
      return {
        title: `Turn on ${name}?`,
        description: `Any app that can reach it can read ${reads}${send ? sends : ""} and receives the channel passwords.${send ? "" : " It cannot send."} Meshtastic apps connect without a password.`,
        action: "Turn on",
        variant: "primary" as const,
      };
    }
    if (action === "allow")
      return {
        title: "Allow settings changes for 1 hour?",
        description: `Any app connected to ${name} can change the name, channels, and settings of ${radio}. A wrong setting can cut the radio off from the mesh. The radio's private key and its network passwords stay hidden from apps, and saving a page without them keeps the stored values. Channel passwords are not hidden.`,
        action: "Allow for 1 hour",
        variant: "primary" as const,
      };
    if (action === "delete")
      return {
        title: `Delete ${name}?`,
        description: `Apps that use it can no longer connect. ${radio} and its history stay.`,
        action: "Delete",
        variant: "danger" as const,
      };
    return null;
  });
</script>

<ConfirmDialog
  open={dialog !== null}
  title={dialog?.title ?? ""}
  description={dialog?.description ?? ""}
  action={dialog?.action}
  variant={dialog?.variant}
  {pending}
  {error}
  focusFallback={pageHeading}
  {onconfirm}
  {oncancel}
>
  {#if asked?.action === "on"}
    <p>This opens port {asked.node.settings.port}. These can connect:</p>
    <ul>
      {#each reach(asked.node, names) as place (place)}<li>
          {place}
        </li>{/each}
    </ul>
  {/if}
</ConfirmDialog>
