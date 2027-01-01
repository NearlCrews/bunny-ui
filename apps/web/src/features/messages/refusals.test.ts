import { describe, expect, it } from "vitest";
import {
  INCONCLUSIVE_ERRORS,
  inconclusiveDetail,
  REFUSALS,
  refusalDetail,
} from "./refusals";

const ALL_DISPATCH_AND_FIRMWARE_CODES = [
  "source_disabled",
  "no_verified_radio_session",
  "no_connected_radio",
  "radio_transmit_disabled_or_unknown",
  "configured_hop_limit_unknown",
  "hop_limit_above_configured",
  "radio_channels_unknown",
  "radio_channel_missing",
  "radio_channel_disabled",
  "command_target_not_found",
  "direct_key_unknown",
  "identity_conflict",
  "message_path_mqtt_only",
  "no_command_radio_selected",
  "transmissions_paused",
  "installation_restored",
  "different_radio",
  "different_network",
  "target_is_radio",
  "messaging_not_available",
  "unsupported_operation",
  "message_text_unavailable",
  "duplicate_packet_id",
  "client_request_unavailable",
  "virtual_node_disabled",
  "app_sending_off",
  "other_target",
  "duty_cycle_limit",
  "rate_limit_exceeded",
  "no_route",
  "got_nak",
  "no_interface",
  "no_channel",
  "too_large",
  "no_response",
  "bad_request",
  "not_authorized",
  "pki_failed",
  "pki_unknown_pubkey",
  "pki_send_fail_public_key",
  "admin_bad_session_key",
  "admin_public_key_unauthorized",
] as const;

describe("message refusal explanations", () => {
  it("maps every dispatch refusal and Meshtastic Routing.Error to a distinct two-sentence cause and next step", () => {
    const texts = new Set<string>();
    for (const code of ALL_DISPATCH_AND_FIRMWARE_CODES) {
      const detail = refusalDetail(code);
      expect(REFUSALS[code], code).toBeTruthy();
      const sentences = detail
        .split(/\.\s+/)
        .map((part) => part.trim())
        .filter(Boolean);
      expect(sentences.length, `${code}: ${detail}`).toBe(2);
      expect(detail.endsWith("."), code).toBe(true);
      expect(texts.has(detail), `duplicate wording for ${code}`).toBe(false);
      texts.add(detail);
    }
    expect(inconclusiveDetail("max_retransmit")).toBe(
      INCONCLUSIVE_ERRORS.max_retransmit,
    );
    expect(inconclusiveDetail("timeout")).toBe(INCONCLUSIVE_ERRORS.timeout);
  });

  it("never tells the user to wait a moment for duty_cycle_limit, pki_unknown_pubkey, or installation_restored", () => {
    expect(refusalDetail("duty_cycle_limit")).toBe(
      "This radio reached its airtime limit. BunnyUI pauses it for 5 minutes, then you can send the message again.",
    );
    for (const code of [
      "duty_cycle_limit",
      "pki_unknown_pubkey",
      "installation_restored",
    ]) {
      expect(refusalDetail(code)).not.toMatch(/wait a moment/i);
    }
    expect(refusalDetail("future_code")).toContain("(future_code)");
    expect(refusalDetail("future_code")).toContain("What happened");
  });
});
