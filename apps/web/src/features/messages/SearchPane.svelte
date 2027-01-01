<script lang="ts">
  import type { Conversation } from "../../shared/messages-api";
  import type { Snapshot } from "../../shared/types";
  import type { MessageSessionState } from "./session";

  let {
    session: _session,
    conversations: _conversations,
    snapshot: _snapshot,
    activeConversation: _activeConversation,
    onselect: _onselect,
    onclose: _onclose,
  }: {
    session: MessageSessionState;
    conversations: readonly Conversation[];
    snapshot: Snapshot | null;
    activeConversation: Conversation | null;
    onselect: (conversationId: string, messageId: string) => void;
    onclose: () => void;
  } = $props();
</script>
