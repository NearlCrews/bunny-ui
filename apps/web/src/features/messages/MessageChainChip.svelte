<script lang="ts">
  import type { Message } from "../../shared/messages-api";
  import type { ThreadStore } from "./thread-store-types";

  let {
    message: _message,
    store: _store,
  }: {
    message: Message;
    store?: ThreadStore;
  } = $props();
</script>
