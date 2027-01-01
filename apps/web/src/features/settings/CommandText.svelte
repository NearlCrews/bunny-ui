<script lang="ts">
  import CopyButton from "../../ui/CopyButton.svelte";

  let { command }: { command: string } = $props();
</script>

<pre class="code-block">{command}</pre>
<div>
  <CopyButton text={command} what="Command">Copy</CopyButton>
</div>
