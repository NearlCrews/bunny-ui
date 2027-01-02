import { describe, expect, it } from "vitest";
import type {
  Conversation,
  DecodingJob,
  Message,
  MessageDelivery,
  MessageNode,
} from "../../shared/messages-api";
import {
  conversationTitle,
  deliveryDetail,
  deliveryLabel,
  jobProgress,
  nodeMark,
  nodeTone,
  previewLine,
  readersLine,
  reasonLabel,
  receivedSignal,
  receptionLine,
} from "./labels";

const node = (name: string | null, own: boolean): MessageNode => ({
  id: `node-${name}`,
  name,
  native_id: "!00000001",
  short_name: null,
  own,
});
const conversation = (changes: Partial<Conversation>): Conversation => ({
  id: "conversation",
  kind: "direct",
  channel: null,
  network_id: "fictional-network",
  nodes: [],
  everyone: false,
  latest_at: null,
  latest: null,
  read_sequence: 0,
  revision: 1,
  stores_text: true,
  unread: 0,
  latest_sequence: 0,
  peer_wrote_last: false,
  replies_to_you: {
    count: 0,
    next_id: null,
    next_sequence: null,
    reviewed_sequence: 0,
  },
  ...changes,
});
const delivery = (changes: Partial<MessageDelivery>): MessageDelivery => ({
  command_id: "command",
  source_id: "source",
  state: "waiting",
  reason: null,
  changed_at: "2026-12-25T12:00:00Z",
  queued_at: "2026-12-25T12:00:00Z",
  earliest_send_at: null,
  dispatched_at: null,
  response_deadline: null,
  can_cancel: false,
  evidence: [],
  ...changes,
});
const job = (changes: Partial<DecodingJob>): DecodingJob => ({
  id: "job",
  channel_id: "channel",
  channel_name: "Fictional",
  network_id: "fictional-network",
  key_revision: 1,
  state: "running",
  code: null,
  since: "2026-12-20T00:00:00Z",
  until: "2026-12-24T00:00:00Z",
  reached: "2026-12-20T00:00:00Z",
  examined: 0,
  decoded: 0,
  messages: 0,
  created_at: "2026-12-25T12:00:00Z",
  ended_at: null,
  ...changes,
});

describe("message labels", () => {
  it("shows the newest message in one line", () => {
    const latest = (changes: object) =>
      conversation({
        kind: "channel",
        channel: "LongFast",
        latest: {
          sender: node("Sam", false),
          outgoing: false,
          origin: "radio",
          text: "All good",
          text_state: "stored",
          ...changes,
        },
      });
    expect(previewLine(latest({}))).toBe("Sam: All good");
    expect(previewLine({ ...latest({}), kind: "direct" })).toBe("All good");
    const sent = { outgoing: true, origin: "web" } as const;
    expect(previewLine(latest(sent))).toBe("You: All good");
    // Nobody here typed the answer of a rule.
    expect(previewLine(latest({ ...sent, origin: "rule" }))).not.toContain(
      "You",
    );
    expect(previewLine(latest({ text: null, text_state: "not_stored" }))).toBe(
      "Sam: Text not saved",
    );
    expect(previewLine(conversation({}))).toBe("No messages yet");
  });

  it("says who can read before a person writes", () => {
    const everyone = conversation({
      kind: "channel",
      channel: "LongFast",
      everyone: true,
    });
    expect(conversationTitle(everyone)).toBe("LongFast (primary channel)");
    expect(conversationTitle({ ...everyone, channel: null })).toBe(
      "Primary channel",
    );
    expect(readersLine(everyone)).toBe("Anyone on this channel can read this.");
    expect(readersLine(everyone, true)).toBe(
      "Anyone on this channel can read this, by radio and over MQTT.",
    );
    expect(
      readersLine(conversation({ nodes: [node("The Barn", false)] })),
    ).toBe(
      "The Barn and everyone who uses this BunnyUI, also with a phone app, can read this.",
    );
  });

  it("names a direct conversation after the other node", () => {
    const own = node("Fictional radio", true);
    expect(
      conversationTitle(
        conversation({ nodes: [own, node("Fictional Ridge", false)] }),
      ),
    ).toBe("Fictional Ridge");
    expect(
      conversationTitle(conversation({ nodes: [own, node(null, false)] })),
    ).toBe("!00000001");
    // Two of a person's own radios can write to each other.
    expect(
      conversationTitle(
        conversation({ nodes: [own, node("Second radio", true)] }),
      ),
    ).toBe("Fictional radio and Second radio");
    expect(
      conversationTitle(conversation({ kind: "channel", channel: "Primary" })),
    ).toBe("Primary");
  });

  it("claims a delivery only for a confirmed message", () => {
    expect(deliveryLabel(delivery({ state: "dispatched" }))).toBe(
      "Handed to radio",
    );
    expect(deliveryLabel(delivery({ state: "delivered" }))).toBe("Delivered");
    for (const state of [
      "dispatched",
      "sent",
      "no_confirmation",
      "unknown",
    ] as const)
      expect(deliveryLabel(delivery({ state }))).not.toMatch(/^Delivered/);
    expect(deliveryDetail(delivery({ state: "unknown" }))).toContain(
      "does not send it again",
    );
    expect(
      deliveryDetail(
        delivery({ state: "refused", reason: "direct_key_unknown" }),
      ),
    ).toContain("does not have the public key of this radio");
    expect(
      deliveryDetail(
        delivery({ state: "refused", reason: "duty_cycle_limit" }),
      ),
    ).toBe(
      "This radio reached its airtime limit. BunnyUI pauses it for 5 minutes, then you can send the message again.",
    );
    expect(
      deliveryDetail(delivery({ state: "refused", reason: "a_new_reason" })),
    ).toBe(
      "The radio refused this message (a_new_reason). Open What happened for the code, then decide whether to try again.",
    );
    expect(reasonLabel("a_new_reason")).toBe(
      "The radio cannot send this message now.",
    );
  });

  it("reports the examined share of a decoding job", () => {
    expect(jobProgress(job({}))).toBe(0);
    expect(jobProgress(job({ reached: "2026-12-23T00:00:00Z" }))).toBe(75);
    expect(jobProgress(job({ state: "finished" }))).toBe(100);
  });
});

describe("the circle of a radio", () => {
  it("shows the short name, then the start of the name, and then the ID", () => {
    const named = node("Pine Ridge Relay", false);
    expect(nodeMark({ ...named, short_name: "PINE" })).toBe("PINE");
    expect(nodeMark({ ...named, short_name: "🦆" })).toBe("🦆");
    expect(nodeMark(named)).toBe("PR");
    expect(nodeMark(node("🌲 Ridge", false))).toBe("🌲R");
    expect(nodeMark(node("Solo", false))).toBe("S");
    expect(nodeMark({ ...node(null, false), native_id: "!0000a1b2" })).toBe(
      "a1b2",
    );
  });

  it("keeps one of six colors for each radio", () => {
    const tone = (native_id: string) =>
      nodeTone({ ...node(null, false), native_id });
    expect(tone("!0000a101")).toBe(tone("!0000a101"));
    const found = ["00", "01", "02", "03", "04", "05", "06", "ff"].map((end) =>
      tone(`!000000${end}`),
    );
    expect(new Set(found)).toEqual(new Set([0, 1, 2, 3, 4, 5]));
    expect(tone("another kind")).toBe(0);
  });
});

describe("how a message came in", () => {
  type Reception = Message["receptions"][number];
  const heard = (changes: Partial<Reception> = {}): Reception => ({
    source_id: "fictional-radio",
    source_name: "Fictional radio",
    received_at: "2026-12-24T12:00:00Z",
    hops_away: 0,
    via_mqtt: false,
    snr_db: -6,
    rssi_dbm: -92,
    ingest_class: "live",
    ...changes,
  });

  it("names the strength of a direct reception by radio", () => {
    expect(receivedSignal([heard()])).toEqual({
      text: "−6 dB · direct",
      strength: "good",
      relayed: false,
    });
    expect(receivedSignal([heard({ snr_db: 0 })]).strength).toBe("strong");
    expect(receivedSignal([heard({ snr_db: -15.25 })]).strength).toBe("faint");
  });

  it("says first how many radios passed the message on", () => {
    expect(receivedSignal([heard({ hops_away: 2, snr_db: -11 })])).toEqual({
      text: "2 hops · −11 dB",
      strength: "good",
      relayed: true,
    });
  });

  it("prefers a direct reception, then fewer hops, and then the stronger one", () => {
    const text = (...items: Reception[]) => receivedSignal(items).text;
    const far = heard({ hops_away: 3, snr_db: 9 });
    const near = heard({ hops_away: 1, snr_db: -3 });
    const unknown = heard({ hops_away: null, snr_db: 12 });
    expect(text(far, near, unknown, heard({ snr_db: -14 }))).toBe(
      "−14 dB · direct",
    );
    expect(text(far, near, unknown)).toBe("1 hop · −3 dB");
    expect(text(far, near, heard({ hops_away: 1, snr_db: 2 }))).toBe(
      "1 hop · 2 dB",
    );
  });

  it("gives no strength for MQTT or for an old reception", () => {
    const mqtt = heard({ via_mqtt: true, snr_db: 7 });
    const none = { strength: "unknown", relayed: false };
    expect(receivedSignal([mqtt])).toEqual({ text: "MQTT", ...none });
    for (const ingest_class of ["cached", "delayed", "retained", "imported"])
      expect(receivedSignal([heard({ ingest_class })])).toEqual({
        text: "",
        ...none,
      });
    expect(receivedSignal([])).toEqual({ text: "", ...none });
    // A radio heard it as well, so its strength counts.
    expect(receivedSignal([mqtt, heard()]).text).toBe("−6 dB · direct");
  });

  it("leaves out what is not known", () => {
    expect(receivedSignal([heard({ snr_db: null })])).toEqual({
      text: "direct",
      strength: "unknown",
      relayed: false,
    });
    expect(receivedSignal([heard({ hops_away: null })]).text).toBe("−6 dB");
    expect(
      receivedSignal([heard({ hops_away: null, snr_db: null })]).text,
    ).toBe("");
  });

  it("says in the details whose signal was measured", () => {
    expect(receptionLine(heard())).toBe("direct, SNR −6 dB, RSSI −92 dBm");
    expect(receptionLine(heard({ hops_away: 2 }))).toBe(
      "2 hops, SNR −6 dB, RSSI −92 dBm, from the last radio that passed it on",
    );
  });
});
