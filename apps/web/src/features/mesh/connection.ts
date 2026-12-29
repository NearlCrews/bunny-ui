import type { Snapshot } from "../../shared/types";
import { isLostState } from "./radio-words";
import type { CollectionHealth } from "./workspace-context";

export interface ConnectionLine {
  text: string;
  detail?: string;
  href?: string;
  action?: string;
  /** Something is lost, so the notice has the mark that asks for a look. */
  lost?: boolean;
}

const HELP = { href: "/sources", action: "Help me fix it" };
const LISTENING = new Set(["connected", "limited", "subscribed", "simulated"]);

/** What to say above the places while something of the person's own fails. */
export function connectionLine(
  snapshot: Snapshot | null,
  health: CollectionHealth,
): ConnectionLine {
  const { processing = "" } = health;
  if (health.kind === "replay")
    return {
      text: "Demonstration with fictional data. No radio is connected.",
      ...(processing ? { detail: processing } : {}),
    };
  if (health.kind === "stopped")
    return {
      text: "Your connections are turned off",
      detail: `BunnyUI records nothing new. ${processing}`.trim(),
      href: "/sources",
      action: "Open Connections",
      lost: true,
    };
  if (health.kind !== "attention") return { text: "" };
  if (processing && !health.attentionCount)
    return {
      text: `${health.label}.`,
      detail: processing,
      href: "/settings/storage",
      action: "Open Storage",
    };
  const waiting = (snapshot?.sources ?? []).filter(
    (source) => source.state !== "disabled" && !LISTENING.has(source.state),
  );
  const lost = waiting.filter((source) => isLostState(source.state));
  const more = processing ? ` ${processing}` : "";
  const [first] = lost.length ? lost : waiting;
  if (!first)
    return {
      text: `${health.label}.`,
      ...(processing ? { detail: processing } : {}),
      href: "/sources",
      action: "Open Connections",
    };
  if (!lost.length)
    return {
      text:
        waiting.length === 1
          ? `Connecting to ${first.name}`
          : `Connecting to ${waiting.length} radios and services`,
      detail: `This can take a minute.${more}`,
    };
  return {
    text:
      lost.length === 1
        ? `${first.name} is disconnected`
        : `${lost.length} connections are lost`,
    detail: `${lost.length === 1 ? "Check its cable or its network." : "Check their cables or the network."} BunnyUI keeps trying.${more}`,
    ...HELP,
    lost: true,
  };
}
