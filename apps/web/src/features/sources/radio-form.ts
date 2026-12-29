import type {
  DirectSettings,
  DirectSource,
  DirectSourceInput,
} from "../../shared/direct-sources-api";
import type {
  MeshCoreSettings,
  MeshCoreSource,
  MeshCoreSourceInput,
} from "../../shared/meshcore-sources-api";
import { usualPort } from "../../shared/mqtt-port";
import type { Network } from "../../shared/sources-api";
import { type CommonDraft, commonDraft, rangeProblem } from "./common-form";
import { nativeIdentityError, publicKeyError } from "./identity";
import type { Problems } from "./source-errors";
import type { RadioItem, RadioKind } from "./source-item";

export type Transport = DirectSettings["transport"];
export type Role = MeshCoreSettings["source_type"];
export type RadioSource = RadioItem["source"];
export type RadioBody = DirectSourceInput | MeshCoreSourceInput;

export const BAUDRATES = [115200, 57600, 38400, 9600] as const;
export const DEFAULT_PORT: Record<RadioKind, number> = {
  meshtastic: 4403,
  meshcore: 5000,
};

export interface RadioDraft extends CommonDraft {
  /** Only MeshCore radios have one. */
  role: Role;
  transport: Transport;
  endpoint: string;
  /** The ID or the public key that must answer. */
  identity: string;
  port: string;
  baudrate: number;
  operation: string;
  handshake: string;
  commandRadio: boolean;
  proxy: boolean;
  broker: string;
  brokerPort: string;
  proxyEncrypted: boolean;
}

export const identityOf = (settings: DirectSettings | MeshCoreSettings) =>
  "expected_public_key" in settings
    ? settings.expected_public_key
    : settings.expected_node_id;

export function radioDraft(
  kind: RadioKind,
  source: RadioSource | null,
  networks: readonly Network[],
): RadioDraft {
  const settings: Partial<DirectSettings & MeshCoreSettings> =
    source?.settings ?? {};
  // An address without a port keeps working, and an IPv6 address has colons too.
  const [, broker = "", brokerPort] =
    /^(.*?)(?::(\d+))?$/.exec(settings.mqtt_proxy_broker ?? "") ?? [];
  const proxyEncrypted = !settings.mqtt_proxy_allow_insecure;
  return {
    ...commonDraft(kind, source, networks),
    role: settings.source_type ?? "companion",
    transport: settings.transport ?? "tcp",
    endpoint: settings.endpoint ?? "",
    identity: source ? identityOf(source.settings) : "",
    port: String(settings.port ?? DEFAULT_PORT[kind]),
    baudrate: settings.baudrate ?? BAUDRATES[0],
    operation: String(settings.operation_timeout_seconds ?? 15),
    handshake: String(settings.handshake_timeout_seconds ?? 90),
    commandRadio: settings.mqtt_command_radio ?? false,
    proxy: settings.mqtt_proxy_enabled ?? false,
    broker,
    brokerPort: brokerPort ?? String(usualPort(proxyEncrypted)),
    proxyEncrypted,
  };
}

/** A repeater answers over its cable or the network. */
export const transportsOf = (kind: RadioKind, role: Role): Transport[] =>
  kind === "meshcore" && role !== "companion"
    ? ["serial", "tcp"]
    : ["serial", "tcp", "ble"];

export function radioProblems(kind: RadioKind, draft: RadioDraft): Problems {
  const identity = (kind === "meshcore" ? publicKeyError : nativeIdentityError)(
    draft.identity,
  );
  const problems: Problems = {
    ...(draft.endpoint.trim()
      ? {}
      : { endpoint: "Enter the address of the radio." }),
    ...(identity ? { identity } : {}),
    ...(draft.transport === "tcp" ? rangeProblem("port", draft.port) : {}),
    ...(draft.proxy
      ? {
          ...(draft.broker.trim()
            ? {}
            : { broker: "Enter the server that the radio uses." }),
          ...rangeProblem("brokerPort", draft.brokerPort),
        }
      : {}),
    ...rangeProblem("operation", draft.operation),
    ...rangeProblem("handshake", draft.handshake),
  };
  if (
    !problems.operation &&
    !problems.handshake &&
    Number(draft.handshake) < Number(draft.operation)
  )
    problems.handshake =
      "Wait at least as long for the radio to answer as for one request.";
  return problems;
}

/** A new connection is stored turned off, so that nothing starts by surprise. */
export function radioBody(
  kind: RadioKind,
  draft: RadioDraft,
  source: RadioSource | null,
): RadioBody {
  const { transport } = draft;
  const common = {
    name: draft.name.trim(),
    network_id: draft.networkId,
    transport,
    endpoint: draft.endpoint.trim(),
    // What does not belong to the way of the connection keeps its usual value.
    port: transport === "tcp" ? Number(draft.port) : DEFAULT_PORT[kind],
    baudrate: (transport === "serial"
      ? draft.baudrate
      : BAUDRATES[0]) as (typeof BAUDRATES)[number],
    enabled: source?.settings.enabled ?? false,
    ingress_per_second: Number(draft.perSecond),
    operation_timeout_seconds: Number(draft.operation),
    handshake_timeout_seconds: Number(draft.handshake),
    ...(source ? { revision: source.revision } : {}),
  };
  const identity = draft.identity.trim().toLowerCase();
  return kind === "meshcore"
    ? { ...common, source_type: draft.role, expected_public_key: identity }
    : {
        ...common,
        expected_node_id: identity,
        mqtt_command_radio: source !== null && draft.commandRadio,
        mqtt_proxy_enabled: source !== null && draft.proxy,
        // The field is not on the page while the switch is off.
        mqtt_proxy_broker: draft.proxy
          ? `${draft.broker.trim()}:${draft.brokerPort.trim()}`
          : ((source as DirectSource | null)?.settings.mqtt_proxy_broker ?? ""),
        mqtt_proxy_allow_insecure: !draft.proxyEncrypted,
      };
}

/** Whether BunnyUI is going to open a connection that it does not hold yet. */
export function takesRadio(
  body: RadioBody,
  source: DirectSource | MeshCoreSource | null,
): boolean {
  if (!source || !body.enabled) return false;
  const saved = source.settings;
  if (!saved.enabled) return true;
  const kind = "expected_public_key" in saved ? "meshcore" : "meshtastic";
  const target = (settings: Partial<DirectSettings & MeshCoreSettings>) =>
    JSON.stringify([
      settings.source_type,
      settings.transport,
      settings.endpoint,
      (
        settings.expected_public_key ?? settings.expected_node_id
      )?.toLowerCase(),
      settings.transport === "tcp" && (settings.port ?? DEFAULT_PORT[kind]),
      settings.transport === "serial" && (settings.baudrate ?? BAUDRATES[0]),
    ]);
  return target(saved) !== target(body);
}
