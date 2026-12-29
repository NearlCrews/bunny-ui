<script lang="ts">
  import ConfirmDialog from "../../ui/ConfirmDialog.svelte";

  let {
    open,
    transport,
    action,
    onconfirm,
    oncancel,
  }: {
    open: boolean;
    transport: string;
    action: string;
    onconfirm: () => void;
    oncancel: () => void;
  } = $props();

  const FIRST: Record<string, string> = {
    ble: " Pair it with this computer first.",
    tcp: " This connection is not encrypted, so use it only on a network that you trust.",
  };
</script>

<!-- BunnyUI cannot see or stop another app that holds the radio. -->
<ConfirmDialog
  {open}
  title="Is the radio free?"
  description={`A radio talks to one app at a time. Close every other app that uses it.${FIRST[transport] ?? ""} BunnyUI stays connected only if the expected radio answers.`}
  {action}
  variant="primary"
  {onconfirm}
  {oncancel}
/>
