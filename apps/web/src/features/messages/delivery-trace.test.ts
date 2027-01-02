import { describe, expect, it } from "vitest";
import type {
  MessageDelivery,
  MessageReaction,
} from "../../shared/messages-api";
import {
  buildDeliveryTrace,
  deliveryNote,
  deliveryTone,
  hasInlineDelivery,
} from "./delivery-trace";

const now = new Date("2026-12-31T15:25:00Z");

const context = (kind: "channel" | "direct" = "direct") => ({
  kind,
  target: kind === "direct" ? "Cedar Ridge" : "LongFast (primary channel)",
  now,
  radioName: (id: string) => (id === "src-harbor-light" ? "Harbor Light" : id),
  gatewayName: (id: string) => (id === "!2b3c4d5e" ? "Cedar Ridge" : undefined),
});

const baseDelivery = (
  changes: Partial<MessageDelivery> = {},
): MessageDelivery => ({
  command_id: "cmd-1",
  source_id: "src-harbor-light",
  state: "waiting",
  reason: null,
  changed_at: "2026-12-31T15:20:00Z",
  queued_at: "2026-12-31T15:20:00Z",
  earliest_send_at: null,
  dispatched_at: null,
  response_deadline: null,
  can_cancel: false,
  evidence: [],
  ...changes,
});

const reaction = (
  delivery: MessageDelivery,
  changes: Partial<MessageReaction> = {},
): MessageReaction => ({
  id: "msg-1",
  sequence: 10,
  packet_id: 1_250_696_962,
  sender: {
    id: "node-harbor",
    native_id: "!1a2b3c4d",
    short_name: null,
    name: "Harbor Light",
    own: true,
  },
  at: "2026-12-31T15:20:00Z",
  origin: "web",
  outgoing: true,
  text: "Check",
  text_state: "stored",
  verified: false,
  conflicting: false,
  receptions: [],
  delivery,
  decoding: null,
  ...changes,
});

describe("delivery trace and notes", () => {
  it("builds chronological What happened steps for delivered, no_confirmation with max_retransmit, dispatched without transmit evidence, refused with duty_cycle_limit, and waiting with pacing", () => {
    const delivered = reaction(
      baseDelivery({
        state: "delivered",
        dispatched_at: "2026-12-31T15:20:02Z",
        response_deadline: "2026-12-31T15:22:02Z",
        evidence: [
          {
            kind: "routing_ack",
            at: "2026-12-31T15:20:05Z",
            source_id: "src-harbor-light",
            source_name: "Harbor Light",
            gateway_id: null,
            gateway_name: null,
            via_mqtt: false,
            self_origin: false,
            error_code: null,
          },
        ],
      }),
    );
    expect(deliveryNote(delivered, context("direct"))).toBe("");
    expect(
      buildDeliveryTrace(delivered, context("direct")).map((s) => s.title),
    ).toEqual([
      "Queued in BunnyUI",
      "Handed to Harbor Light",
      "Confirmed by Cedar Ridge",
    ]);

    const noConfirm = reaction(
      baseDelivery({
        state: "no_confirmation",
        dispatched_at: "2026-12-31T15:20:02Z",
        response_deadline: "2026-12-31T15:22:02Z",
        evidence: [
          {
            kind: "routing_error",
            at: "2026-12-31T15:20:30Z",
            source_id: "src-harbor-light",
            source_name: "Harbor Light",
            gateway_id: null,
            gateway_name: null,
            via_mqtt: false,
            self_origin: false,
            error_code: "max_retransmit",
          },
        ],
      }),
    );
    expect(deliveryTone("no_confirmation")).toBe("attention");
    const noConfirmSteps = buildDeliveryTrace(noConfirm, context("direct"));
    expect(noConfirmSteps.map((s) => s.title)).toEqual([
      "Queued in BunnyUI",
      "Handed to Harbor Light",
      "Radio stopped retrying",
      "Confirmation window ended",
    ]);
    expect(noConfirmSteps[2]?.code).toBe("max_retransmit");

    const dispatched = reaction(
      baseDelivery({
        state: "dispatched",
        dispatched_at: "2026-12-31T15:20:02Z",
        response_deadline: "2026-12-31T15:22:02Z",
      }),
    );
    expect(deliveryTone("dispatched")).toBe("neutral");
    expect(deliveryNote(dispatched, context("channel"))).toBe(
      "Harbor Light has the message. No other radio reported hearing it, so BunnyUI cannot tell whether it went out.",
    );
    const dispatchedSteps = buildDeliveryTrace(dispatched, context("channel"));
    expect(dispatchedSteps.at(-1)).toMatchObject({
      title: "Confirmation window ended",
      tone: "neutral",
    });

    const refused = reaction(
      baseDelivery({
        state: "refused",
        reason: "duty_cycle_limit",
        dispatched_at: "2026-12-31T15:20:02Z",
        evidence: [
          {
            kind: "routing_error",
            at: "2026-12-31T15:20:03Z",
            source_id: "src-harbor-light",
            source_name: "Harbor Light",
            gateway_id: null,
            gateway_name: null,
            via_mqtt: false,
            self_origin: false,
            error_code: "duty_cycle_limit",
          },
        ],
      }),
    );
    expect(deliveryTone("refused")).toBe("danger");
    const refusedSteps = buildDeliveryTrace(refused, context("direct"));
    expect(refusedSteps.at(-1)).toMatchObject({
      title: "Refused by radio",
      code: "duty_cycle_limit",
      tone: "danger",
    });

    const waiting = reaction(
      baseDelivery({
        state: "waiting",
        earliest_send_at: "2026-12-31T15:25:08Z",
        can_cancel: true,
      }),
    );
    expect(deliveryNote(waiting, context("direct"))).toBe(
      "Leaves in about 8 seconds.",
    );
    expect(
      buildDeliveryTrace(waiting, context("direct")).map((s) => s.title),
    ).toEqual(["Queued in BunnyUI", "Waiting for radio pacing"]);

    expect(hasInlineDelivery("dispatched")).toBe(false);
    expect(hasInlineDelivery("sent")).toBe(false);
    expect(hasInlineDelivery("delivered")).toBe(false);
    expect(hasInlineDelivery("waiting")).toBe(true);
    expect(hasInlineDelivery("no_confirmation")).toBe(true);
    expect(hasInlineDelivery("refused")).toBe(true);
    expect(hasInlineDelivery("unknown")).toBe(true);
    expect(hasInlineDelivery("expired")).toBe(true);
    expect(hasInlineDelivery("canceled")).toBe(true);
  });
});
