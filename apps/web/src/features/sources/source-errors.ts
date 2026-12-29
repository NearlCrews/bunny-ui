import { ApiError, errorMessage } from "../../shared/api";

export type FieldName =
  | "name"
  | "endpoint"
  | "identity"
  | "port"
  | "operation"
  | "handshake"
  | "perSecond"
  | "network"
  | "broker"
  | "brokerPort"
  | "hostname"
  | "topics"
  | "username";
export type Problems = Partial<Record<FieldName, string>>;

const RADIO_ADDRESS =
  "Check the address. It does not fit this kind of connection.";
const PROXY_ADDRESS =
  "Enter the name or the IP address of the server, without mqtt:// or a port.";
const OTHER_MESH = "Choose a mesh group of the same kind as the radio.";

/** What the server refuses about one field, in words that say what to do. */
const FIELDS: Record<string, readonly [FieldName, string]> = {
  invalid_radio_endpoint: ["endpoint", RADIO_ADDRESS],
  invalid_transport: ["endpoint", RADIO_ADDRESS],
  meshcore_repeater_bluetooth_unsupported: [
    "endpoint",
    "BunnyUI cannot reach a repeater over Bluetooth. Use USB or your network.",
  ],
  serial_path_not_allowed: [
    "endpoint",
    "This installation is not allowed to use that USB device. The deployment guide shows how to allow it.",
  ],
  invalid_native_node: ["identity", "Check the ID of the radio."],
  invalid_meshcore_public_key: ["identity", "Check the public key."],
  invalid_radio_timeout: [
    "handshake",
    "Wait at least as long for the radio to answer as for one request.",
  ],
  meshcore_network_id_limit: [
    "network",
    "This mesh group cannot hold MeshCore radios. Choose another one.",
  ],
  network_protocol_mismatch: ["network", OTHER_MESH],
  invalid_network_protocol: ["network", OTHER_MESH],
  invalid_broker_address: [
    "hostname",
    "Enter only the name or the IP address, without mqtt:// or a path.",
  ],
  invalid_proxy_broker: ["broker", PROXY_ADDRESS],
  proxy_broker_required: ["broker", PROXY_ADDRESS],
  invalid_mqtt_topics: [
    "topics",
    "Check the topics. A wildcard stands alone between two slashes.",
  ],
  invalid_broker_credentials: [
    "username",
    "Enter the username and the password again, without line breaks.",
  ],
  secret_reentry_required: [
    "username",
    "Enter the username and the password again. BunnyUI does not send the saved ones to another address.",
  ],
};

const OTHERS: Record<string, string> = {
  radio_ownership_conflict:
    "Another connection already uses this radio. Turn that one off first.",
  fixture_source_active:
    "A real connection cannot run beside the fictional data of a demonstration.",
  revision_conflict:
    "Someone else changed this in the meantime. Open it again to see the current settings.",
  invalid_channel_key:
    "This is not a channel password. Copy it from the settings of the channel.",
  invalid_channel:
    "Use up to 32 letters, numbers, spaces, periods, underscores, or hyphens in the name.",
  secret_storage_unavailable:
    "BunnyUI cannot store passwords and keys at the moment. Nothing was saved.",
  permission_denied: "Your account is not allowed to change this.",
};

const codeOf = (failure: unknown): string =>
  failure instanceof ApiError ? failure.code : "";

export function fieldProblem(failure: unknown): Problems {
  const code = codeOf(failure);
  if (!Object.hasOwn(FIELDS, code)) return {};
  const [field, text] = FIELDS[code] as readonly [FieldName, string];
  return { [field]: text };
}

export function sourceError(failure: unknown): string {
  const code = codeOf(failure);
  return (
    Object.values(fieldProblem(failure))[0] ??
    (Object.hasOwn(OTHERS, code) ? OTHERS[code] : undefined) ??
    errorMessage(failure)
  );
}
