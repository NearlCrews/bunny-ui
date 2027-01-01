type CodeMap = Readonly<Record<string, string>>;

/** Plain two-sentence explanations (what happened, then what to do) for every refusal code. */
export const REFUSALS: CodeMap = {
  // Pre-submission and dispatch refusals
  source_disabled:
    "This radio is turned off in Connections. Turn it on before sending.",
  no_verified_radio_session:
    "This radio is not connected now. Wait for it to reconnect, or check Connections.",
  no_connected_radio:
    "No connected radio is available to send this message. Check Connections, then try again.",
  radio_transmit_disabled_or_unknown:
    "Sending is turned off on this radio, or BunnyUI has not read that setting yet. Enable transmit on the radio, or wait for its settings to load.",
  configured_hop_limit_unknown:
    "BunnyUI has not read the hop limit of this radio yet. Wait for the radio connection to finish loading, then try again.",
  hop_limit_above_configured:
    "This message asked for more hops than the radio allows. Send it again so BunnyUI uses the current hop limit.",
  radio_channels_unknown:
    "BunnyUI has not read the channels of this radio yet. Wait for the radio connection to finish loading, then try again.",
  radio_channel_missing:
    "This radio does not have this channel. Choose another radio, or add the channel on the radio.",
  radio_channel_disabled:
    "This channel is turned off on the radio. Turn it on in the radio settings, or choose another radio.",
  command_target_not_found:
    "BunnyUI does not know this radio in this mesh. Wait until BunnyUI hears it again, then try again.",
  direct_key_unknown:
    "BunnyUI does not have the public key of this radio yet, so others could read the message. Wait until it shares its key, or ask it for its name on the map.",
  identity_conflict:
    "This radio showed two different public keys. Review and choose the right key on the radio page before sending.",
  message_path_mqtt_only:
    "This radio reaches you only over MQTT, and BunnyUI cannot send messages that way yet. Wait until a radio hears it over the air.",
  no_command_radio_selected:
    "No radio is allowed to send over MQTT for this path. Allow it in the radio settings in Connections.",
  transmissions_paused:
    "Sending is paused in BunnyUI. Turn on sending before you try again.",
  installation_restored:
    "BunnyUI was restored from a backup before this message left. Reload the page, check the conversation, and send it again if needed.",
  different_radio:
    "This connection now leads to a different physical radio. Check Connections, then choose the right radio to send.",
  different_network:
    "The chosen radio belongs to a different mesh. Choose a radio in this mesh and try again.",
  target_is_radio:
    "A radio cannot send a direct message to itself. Choose another recipient or sending radio.",
  messaging_not_available:
    "BunnyUI cannot send messages through this kind of radio. Choose a direct Meshtastic radio instead.",
  unsupported_operation:
    "This radio does not support this message action. Choose another radio or check its firmware.",
  message_text_unavailable:
    "The queued text was removed before the radio could send it. Write the message again if you still want to send it.",
  duplicate_packet_id:
    "The radio already used that packet number. Send the message again to assign a new packet number.",
  client_request_unavailable:
    "The connected phone app closed before its message left the queue. Send the message again from the app or here.",
  virtual_node_disabled:
    "The phone app connection was turned off before this message left. Turn it back on in Settings, or send from BunnyUI.",
  app_sending_off:
    "Sending from the phone app connection was turned off. Allow app sending in Settings, or send from BunnyUI.",
  other_target:
    "That phone app connection is limited to a different recipient. Send from BunnyUI or change its settings.",
  // Meshtastic firmware Routing.Error codes
  duty_cycle_limit:
    "This radio reached its airtime limit. BunnyUI pauses it for 5 minutes, then you can send the message again.",
  rate_limit_exceeded:
    "This radio is limiting how fast it can send. Wait a minute for traffic to slow down, then try again.",
  no_route:
    "No radio along the path knew how to reach the recipient. Wait until the mesh hears it again, or move closer and try again.",
  got_nak:
    "A radio along the path refused to forward this message. Try again later, or check whether the recipient is still in range.",
  no_interface:
    "The radio had no active wireless interface to send on. Check the radio's LoRa setting and power, then try again.",
  no_channel:
    "The radio firmware could not find this channel. Check the radio's channel list, or choose another radio.",
  too_large:
    "This message exceeded the radio's packet size limit. Shorten the message and try again.",
  no_response:
    "The radio received no answer for this packet. Check whether the recipient is in range, then decide whether to send again.",
  bad_request:
    "The radio firmware rejected the packet format. Edit the message and send it again.",
  not_authorized:
    "The radio refused this packet because authorization failed. Check the channel or admin keys on both radios.",
  pki_failed:
    "Public-key encryption failed for this direct message. Refresh the recipient's key on the radio page, then try again.",
  pki_unknown_pubkey:
    "Your radio does not have the recipient's public key. Wait for the recipient to share its node info, or ask for its name on the map.",
  pki_send_fail_public_key:
    "Your radio could not send because its saved key for this recipient did not match. Review the recipient's public key before sending again.",
  admin_bad_session_key:
    "The radio rejected the packet's session key. Reconnect the radio in Connections, then try again.",
  admin_public_key_unauthorized:
    "The recipient radio does not accept this sender's key. Check the authorized keys on the target radio.",
};

/** Inconclusive firmware errors shown in delivery history rather than as refusals. */
export const INCONCLUSIVE_ERRORS: CodeMap = {
  max_retransmit:
    "The radio stopped retrying after no acknowledgment arrived. The message may still have reached the recipient.",
  timeout:
    "The radio timed out waiting for a reply. The message may still have arrived.",
};

export function refusalDetail(code: string | null | undefined): string {
  if (code && REFUSALS[code]) return REFUSALS[code];
  return code
    ? `The radio refused this message (${code}). Open What happened for the code, then decide whether to try again.`
    : "The radio refused this message. Open What happened, then decide whether to try again.";
}

export function inconclusiveDetail(code: string | null | undefined): string {
  return (
    (code && INCONCLUSIVE_ERRORS[code]) ||
    "The radio stopped waiting for a reply. The message may still have arrived."
  );
}
