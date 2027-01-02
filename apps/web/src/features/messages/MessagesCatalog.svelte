<script lang="ts">
  import type {
    Conversation,
    DeliveryState,
    Message,
    MessageDelivery,
    MessageNode,
  } from "../../shared/messages-api";
  import Composer from "./Composer.svelte";
  import { setDeliveryContext } from "./delivery-trace";
  import { emptyDraft } from "./draft";
  import MessageItem from "./MessageItem.svelte";

  const uid = $props.id();
  const at = "2026-12-24T12:30:00Z";
  const node = (id: string, name: string, own = false): MessageNode => ({
    id,
    name,
    short_name: null,
    native_id: `!0000000${id.slice(-1)}`,
    own,
  });
  const ridge = node("fictional-ridge-1", "Fictional Ridge");
  const valley = node("fictional-valley-3", "Fictional Valley");
  const radio = node("fictional-radio-2", "Fictional radio", true);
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
    to_you: false,
    reactions: [],
  };
  const rx = (
    id: string,
    sequence: number,
    sender: MessageNode,
    extra: Partial<Message> = {},
  ): Message => ({
    ...received,
    id,
    sequence,
    sender,
    text: "👍",
    verified: false,
    tapback: true,
    answers_packet: true,
    reply_to: "reference",
    receptions: [],
    ...extra,
  });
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
  const stories: Array<[string, Message]> = [
    [
      "Received with grouped reactions",
      {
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
        reactions: [
          rx("rx-1", 2, radio, {
            outgoing: true,
            origin: "web",
            delivery: delivery("sent"),
          }),
          rx("rx-2", 3, valley),
        ],
      },
    ],
    [
      "Received, text not stored",
      { ...received, text: null, text_state: "not_stored" },
    ],
    [
      "Waiting",
      sent("waiting", null, { earliest_send_at: "2026-12-24T12:35:08Z" }),
    ],
    ["Handed to radio", sent("dispatched")],
    ["Delivered", sent("delivered")],
    ["Not confirmed", sent("no_confirmation")],
    ["Refused (airtime limit)", sent("refused", "duty_cycle_limit")],
    ["Refused (missing public key)", sent("refused", "pki_unknown_pubkey")],
    ["May have been sent", sent("unknown")],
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
    replies_to_you: {
      count: 0,
      next_id: null,
      next_sequence: null,
      reviewed_sequence: 0,
    },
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
    {#each stories as [name], index (name)}
      <option value={index}>{name}</option>
    {/each}
  </select>
</div>
{#if story}
  <ol class="messages-items">
    <MessageItem
      message={story[1]}
      answered={undefined}
      context={{
        canAct: true,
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
