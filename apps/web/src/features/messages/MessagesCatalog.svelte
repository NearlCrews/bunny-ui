<script lang="ts">
  import type {
    Conversation,
    DeliveryState,
    Message,
    MessageDelivery,
  } from "../../shared/messages-api";
  import Composer from "./Composer.svelte";
  import { setDeliveryContext } from "./delivery-trace";
  import { emptyDraft } from "./draft";
  import MessageItem from "./MessageItem.svelte";

  const uid = $props.id();
  const at = "2026-12-24T12:30:00Z";
  const ridge = {
    id: "fictional-ridge",
    name: "Fictional Ridge",
    native_id: "!00000001",
    own: false,
  };
  const valley = {
    id: "fictional-valley",
    name: "Fictional Valley",
    native_id: "!00000003",
    own: false,
  };
  const radio = {
    id: "fictional-radio",
    name: "Fictional radio",
    native_id: "!00000002",
    own: true,
  };
  const delivery = (
    state: DeliveryState,
    reason: string | null = null,
    extra: Partial<MessageDelivery> = {},
  ): MessageDelivery => ({
    command_id: "fictional-command",
    source_id: "fictional-radio",
    state,
    reason,
    changed_at: at,
    queued_at: at,
    earliest_send_at: null,
    dispatched_at: state === "waiting" ? null : at,
    response_deadline:
      state === "dispatched" || state === "no_confirmation"
        ? "2026-12-24T12:32:00Z"
        : null,
    can_cancel: state === "waiting",
    evidence: [],
    ...extra,
  });
  const received: Message = {
    id: "reference",
    sequence: 1,
    at,
    sender: ridge,
    outgoing: false,
    origin: "radio",
    text: "The fictional trail is open.",
    text_state: "stored",
    verified: true,
    conflicting: false,
    tapback: false,
    answers_packet: false,
    reply_to: null,
    delivery: null,
    decoding: null,
    receptions: [
      {
        source_id: "fictional-radio",
        source_name: "Fictional radio",
        received_at: at,
        hops_away: 2,
        via_mqtt: false,
        snr_db: 6.25,
        rssi_dbm: -92,
        ingest_class: "live",
      },
    ],
    packet_id: 305_419_896,
    reply_preview: null,
    reactions: [],
  };
  const sampleReactions: Message[] = [
    {
      ...received,
      id: "rx-1",
      sequence: 2,
      sender: radio,
      outgoing: true,
      origin: "web",
      text: "👍",
      verified: false,
      tapback: true,
      answers_packet: true,
      reply_to: "reference",
      receptions: [],
      delivery: delivery("sent"),
    },
    {
      ...received,
      id: "rx-2",
      sequence: 3,
      sender: valley,
      text: "👍",
      verified: false,
      tapback: true,
      answers_packet: true,
      reply_to: "reference",
    },
  ];
  const sent = (
    state: DeliveryState,
    reason: string | null = null,
    extra: Partial<MessageDelivery> = {},
  ): Message => ({
    ...received,
    sender: radio,
    outgoing: true,
    origin: "web",
    text: "Thank you. We start at noon.",
    verified: false,
    receptions: [],
    delivery: delivery(state, reason, extra),
  });
  const stories: Array<{
    name: string;
    message: Message;
  }> = [
    {
      name: "Received with grouped reactions",
      message: {
        ...received,
        answers_packet: true,
        reply_to: "earlier",
        reply_preview: {
          id: "earlier",
          sender: valley,
          outgoing: false,
          at: "2026-12-24T12:25:00Z",
          text: "Is the south footbridge open?",
          text_state: "stored",
        },
        reactions: sampleReactions,
      },
    },
    {
      name: "Received, text not stored",
      message: { ...received, text: null, text_state: "not_stored" },
    },
    {
      name: "Waiting",
      message: sent("waiting", null, {
        earliest_send_at: "2026-12-24T12:35:08Z",
      }),
    },
    { name: "Handed to radio", message: sent("dispatched") },
    { name: "Delivered", message: sent("delivered") },
    { name: "Not confirmed", message: sent("no_confirmation") },
    {
      name: "Refused (airtime limit)",
      message: sent("refused", "duty_cycle_limit"),
    },
    {
      name: "Refused (missing public key)",
      message: sent("refused", "pki_unknown_pubkey"),
    },
    { name: "May have been sent", message: sent("unknown") },
  ];
  const conversation: Conversation = {
    id: "reference",
    kind: "direct",
    channel: null,
    everyone: false,
    latest: null,
    network_id: "fictional-network",
    nodes: [radio, ridge],
    latest_at: at,
    read_sequence: 1,
    revision: 1,
    stores_text: true,
    unread: 0,
    latest_sequence: 1,
    peer_wrote_last: false,
    unread_replies_to_own: 0,
  };
  let selected = $state(0);
  let draft = $state({
    ...emptyDraft(),
    sourceId: "fictional-radio",
    replyTo: {
      id: "reference",
      name: "Fictional Ridge",
      snippet: "The fictional trail is open.",
    },
  });
  const story = $derived(stories[selected]);

  setDeliveryContext({
    kind: "direct",
    target: "Fictional Ridge",
    canSend: true,
    now: new Date("2026-12-24T12:35:00Z"),
    radioName: () => "Fictional radio",
    onretry: (item, mode) => {
      draft = { ...draft, text: item.text ?? "", retryMode: mode };
    },
  });
</script>

<p class="lede">
  Fictional messages in the production components. Nothing is stored or sent.
</p>
<div class="ui-field">
  <label for={uid}>Message state</label>
  <select id={uid} bind:value={selected}>
    {#each stories as option, index (option.name)}
      <option value={index}>{option.name}</option>
    {/each}
  </select>
</div>
{#if story}
  <ol class="messages-items">
    <MessageItem
      message={story.message}
      answered={undefined}
      context={{
        canAct: true,
        canCancel: false,
        canDelete: false,
        radioName: "Fictional radio",
      }}
    />
  </ol>
{/if}
<Composer
  textId={`${uid}-text`}
  {conversation}
  senders={{
    epoch: "reference",
    max_bytes: 200,
    paused: false,
    senders: [
      {
        source_id: "fictional-radio",
        name: "Fictional radio",
        physical_id: "!00000002",
        ready: false,
        reason: "no_verified_radio_session",
        channel_index: 0,
        over_mqtt: false,
      },
    ],
  }}
  canSend
  bind:draft
  onsend={() => Promise.resolve()}
  onerror={() => ""}
/>
