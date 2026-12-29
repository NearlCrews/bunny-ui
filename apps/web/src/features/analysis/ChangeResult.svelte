<script lang="ts">
  let { change }: { change: { error: string; status: string } } = $props();
</script>

<p class="field-error" role="alert">{change.error}</p>
<p class="action-status" role="status">{change.status}</p>
