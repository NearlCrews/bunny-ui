import { dateTime } from "../../shared/format";
import type { AccessKey, Publication } from "../../shared/publications-api";
import type { Fact } from "./facts";

export const NAME_PORT = 4403;
const DAY_MS = 86_400_000;
const WARNING_DAYS = 14;

const STATE_LABELS: Record<string, string> = {
  published: "Published",
  port_closed: "Port closed",
  name_conflict: "Name conflict",
  binding_changed: "Review needed",
  off: "Off",
  starting: "Starting",
  retiring: "Deleting",
  waiting_for_key: "Not added yet",
  connecting: "Connecting",
  expired: "Sign-in expired",
  removed: "Removed in Tailscale",
  tag_refused: "Tag refused",
  unavailable: "Publisher not running",
};

export const nameStateLabel = (name: Publication): string =>
  STATE_LABELS[name.state ?? "starting"] ?? "Not confirmed";

const KEY_PROBLEMS: Record<string, string> = {
  access_key_missing: "Add a Tailscale token, so that BunnyUI can add it.",
  access_key_refused:
    "Tailscale refused the stored token. Save a new token, so that BunnyUI can add it.",
  access_key_expired:
    "The stored Tailscale token has expired. Save a new token, so that BunnyUI can add it.",
  access_key_unreachable:
    "BunnyUI cannot reach Tailscale to add it. It keeps trying.",
  access_key_unreadable:
    "BunnyUI cannot open the stored Tailscale token. Save the token again.",
};

/** Say what is wrong and what to do about it, or nothing. */
export function nameProblem(name: Publication, virtualNodeOn: boolean): string {
  const { code, full_name: fullName } = name.status ?? {};
  switch (name.state) {
    case "waiting_for_key":
      return `This name is not in Tailscale yet. ${
        KEY_PROBLEMS[code ?? ""] ??
        "Tailscale did not accept the new device. Try again."
      }`;
    case "name_conflict":
      return `Tailscale gave this device the name ${fullName ?? "of its choice"}, because another device already has ${name.label}. Apps cannot connect. Delete this name and choose another, or free the name in Tailscale and rename this device there.`;
    case "binding_changed":
      return "This name now leads to another radio or Tailscale account, so apps cannot connect. Review it.";
    case "port_closed":
      return virtualNodeOn
        ? "Tailscale is connected, but the port does not accept apps yet. Check that the connectors service is running."
        : "Apps cannot connect until you turn this connection on.";
    case "connecting":
      return code === "needs_approval"
        ? "Approve this device in the Tailscale admin console."
        : code
          ? "BunnyUI cannot reach Tailscale. Check the internet connection of this computer. BunnyUI keeps trying."
          : "";
    case "expired":
      return "The sign-in of this device has expired in Tailscale. Try again to add a new device with the same name.";
    case "removed":
      return code === "device_state_missing"
        ? "BunnyUI no longer has the details of this device. Try again to add a new device with the same name."
        : "Someone removed this device in Tailscale. Try again to add it with the same name, or delete the name here.";
    case "tag_refused":
      return "Tailscale does not allow the tag tag:bunnyui. Add the tag to your tailnet policy with an owner, then try again.";
    case "unavailable":
      return "Start the BunnyUI publisher on the Docker host to publish this name.";
    case "unknown":
      return "BunnyUI has no recent report about this name. Check that the connectors service is running.";
    default:
      return "";
  }
}

/** The states that a new attempt can end. A person decides, because it adds a device. */
export const canRetry = (name: Publication): boolean =>
  ["expired", "removed", "tag_refused"].includes(name.state ?? "") ||
  (name.state === "waiting_for_key" &&
    !name.status?.code?.startsWith("access_key_"));

export interface NameChange {
  /** The name that apps use until the change ends. */
  current: Publication | null;
  next: Publication | null;
  /** Names that are being deleted. */
  leaving: Publication[];
}

/** Sort the names of one virtual node into the steps of a name change. */
export function nameChange(
  names: readonly Publication[],
  virtualNodeId: string,
): NameChange {
  const own = names.filter((item) => item.virtual_node_id === virtualNodeId);
  const leaving = own.filter((item) => item.state === "retiring");
  const present = own.filter((item) => item.state !== "retiring");
  const next =
    present.find((item) =>
      present.some((older) => older.id === item.replaces_id),
    ) ?? null;
  return {
    current: present.find((item) => item !== next) ?? null,
    next,
    leaving,
  };
}

/** One line for the page of the connection. A viewer sees only the state. */
export function nameLine(
  names: readonly Publication[],
  node: { id: string; on: boolean },
  showNames: boolean,
): string {
  const { current, next, leaving } = nameChange(names, node.id);
  const state = (name: Publication): string =>
    showNames
      ? `${name.label}, ${nameStateLabel(name).toLowerCase()}`
      : nameStateLabel(name);
  const look = [current, next].some(
    (name) => showNames && name && nameProblem(name, node.on),
  )
    ? ". Needs a look."
    : "";
  if (current && next) return `The name is changing${look}`;
  if (current) return `${state(current)}${look}`;
  if (leaving[0]) return state(leaving[0]);
  return node.on ? "For other networks" : "None";
}

const UNREPORTED = ["off", "starting", "unknown", "retiring", "unavailable"];

/** Exact values for an expert. Only a present report says something about Tailscale and the port. */
export function nameFacts(name: Publication): Fact[] {
  const { tailnet, port_open: open, observed_at: seen } = name.status ?? {};
  const reported = !UNREPORTED.includes(name.state ?? "");
  const facts: Fact[] = [
    ["Port", `${NAME_PORT}${reported ? (open ? ", open" : ", closed") : ""}`],
  ];
  if (reported)
    facts.push([
      "Tailscale",
      tailnet === "connected" ? "Connected" : "Not connected",
    ]);
  if (seen && name.state !== "retiring")
    facts.push(["Last report", dateTime(seen)]);
  return facts;
}

/** What a name opens to everybody who can use it. */
export const nameReach = (radio: string, sends: boolean): string =>
  `can connect to port ${NAME_PORT} without a password. They can read the messages of ${radio}${sends ? ", send as it," : ""} and receive the channel passwords.`;

const LABEL = /^[a-z0-9](?:[a-z0-9-]{0,38}[a-z0-9])?$/;
export const labelError = (value: string): string =>
  LABEL.test(value.trim().toLowerCase())
    ? ""
    : "Use a short name with 1 to 40 letters, digits, or hyphens. Start and end with a letter or digit.";

const TOKEN_STATES: Record<string, string> = {
  valid: "Accepted by Tailscale",
  unchecked: "Saved, not checked yet",
  refused: "Refused by Tailscale",
  expired: "Expired",
  unreachable: "Not checked, because Tailscale could not be reached",
  unreadable: "Cannot be opened",
};
export const tokenStateLabel = (token: AccessKey): string =>
  token.stored ? (TOKEN_STATES[token.state ?? ""] ?? "Not confirmed") : "None";

export function tokenFacts(token: AccessKey): Fact[] {
  const facts: Fact[] = [["Stored token", tokenStateLabel(token)]];
  if (token.expires_at) facts.push(["Expires", dateTime(token.expires_at)]);
  if (token.checked_at)
    facts.push(["Last checked", dateTime(token.checked_at)]);
  return facts;
}

/** A token that ends soon needs attention before it stops a change. */
export function tokenProblem(token: AccessKey, now: number): string {
  if (!token.stored) return "";
  const rest =
    "Existing names keep working, but BunnyUI cannot add or remove a device in Tailscale.";
  if (token.state === "expired") return `The token has expired. ${rest}`;
  if (token.state === "refused") return `Tailscale refused the token. ${rest}`;
  if (token.state === "unreadable")
    return `The token cannot be opened. Save it again. ${rest}`;
  if (!token.expires_at) return "";
  const days = Math.ceil((Date.parse(token.expires_at) - now) / DAY_MS);
  if (days > WARNING_DAYS) return "";
  return days <= 1
    ? "The token expires within a day. Save a new one."
    : `The token expires in ${days} days. Save a new one before then.`;
}

/** The name waits for a token that a person has to save. */
export const needsToken = (name: Publication): boolean =>
  name.state === "waiting_for_key" &&
  /^access_key_(?!unreachable)/.test(name.status?.code ?? "");

/** What the link to the page of the token offers. */
export const tokenAction = (token: AccessKey | null): string =>
  token?.stored ? "Replace the Tailscale token" : "Add a Tailscale token";

export const tokenUsable = (token: AccessKey | null): boolean =>
  token?.stored === true &&
  !["refused", "expired", "unreadable"].includes(token.state ?? "");
