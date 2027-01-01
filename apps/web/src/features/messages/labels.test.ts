import { describe, expect, it } from "vitest";
import type {
  Conversation,
  DecodingJob,
  MessageDelivery,
  MessageNode,
} from "../../shared/messages-api";
import {
  conversationTitle,
  deliveryDetail,
  deliveryLabel,
  jobProgress,
  previewLine,
  readersLine,
  reasonLabel,
} from "./labels";

const node = (name: string | null, own: boolean): MessageNode => ({
  id: `node-${name}`,
  name,
  native_id: "!00000001",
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
