<script lang="ts">
  import type { SearchBridge, ThreadStore } from "./thread-store-types";

  let {
    store: _store,
    searchBridge: _searchBridge,
  }: {
    store: ThreadStore;
    searchBridge?: SearchBridge;
  } = $props();
</script>
