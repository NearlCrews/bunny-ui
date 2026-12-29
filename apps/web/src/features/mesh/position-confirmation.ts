import type { PositionOverrideInput } from "../../shared/node-api";
import type { WorkspaceNode } from "./types";

export interface PendingPosition {
  desired: PositionOverrideInput | null;
  baselineCursor: string;
}

export function overrideProjectsIntoView(
  view: {
    fixture: boolean;
    explicitRange: boolean;
    range: { until: string };
  },
  nowMs = Date.now(),
): boolean {
  if (!view.fixture && !view.explicitRange) return true;
  const untilMs = Date.parse(view.range.until);
  if (Number.isNaN(untilMs)) return true;
  return untilMs > nowMs;
}

export function positionConfirmed(
  pending: PendingPosition,
  node: WorkspaceNode,
  cursor: string,
): boolean {
  if (cursor === pending.baselineCursor) return false;
  if (pending.desired === null)
    return node.position?.origin !== "operator_override";
  return (
    node.position?.origin === "operator_override" &&
    Math.abs(node.position.latitude - pending.desired.latitude) < 0.00000005 &&
    Math.abs(node.position.longitude - pending.desired.longitude) < 0.00000005
  );
}

export function positionReason(reason: string | undefined): string {
  switch (reason) {
    case "operator_override":
      return "This place was set by hand. It stays until someone removes it.";
    case "retained_finer":
      return "The newest report of this radio is less exact. BunnyUI shows an earlier, more exact one that fits it.";
    case "latest":
      return "The radio reported this place itself.";
    case "none":
      return "BunnyUI does not know where this radio is.";
    default:
      return "BunnyUI does not know how this place was found.";
  }
}
