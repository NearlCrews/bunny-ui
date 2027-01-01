<script lang="ts">
  import type { Conversation } from "../../shared/messages-api";
  import type { Snapshot } from "../../shared/types";
  import type { SearchController } from "./search-bridge.svelte";
  import type { MessageSessionState } from "./session";

  let {
    session: _session,
    conversations: _conversations,
    snapshot: _snapshot,
    activeConversation: _activeConversation,
    searchBridge: _searchBridge,
    onselect: _onselect,
    onclose: _onclose,
    onexpired: _onexpired,
  }: {
    session: MessageSessionState;
    conversations: readonly Conversation[];
    snapshot: Snapshot | null;
    activeConversation: Conversation | null;
    searchBridge?: SearchController;
    onselect: (conversationId: string, messageId: string) => void;
    onclose: () => void;
    onexpired?: () => void;
  } = $props();
</script>
