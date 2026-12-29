import type { Network } from "../../shared/sources-api";
import type { FieldName, Problems } from "./source-errors";
import { networksFor, type SourceItem } from "./source-item";

/** The answers that every kind of connection has. */
export interface CommonDraft {
  name: string;
  /** Empty means a new mesh with the name below. */
  networkId: string;
  newNetwork: string;
  perSecond: string;
}

export function commonDraft(
  kind: SourceItem["kind"],
  source: SourceItem["source"] | null,
  networks: readonly Network[],
): CommonDraft {
  const settings = source?.settings;
  return {
    name: settings?.name ?? "",
    networkId: settings?.network_id ?? networksFor(kind, networks)[0]?.id ?? "",
    newNetwork: kind === "meshcore" ? "My MeshCore mesh" : "My mesh",
    perSecond: String(settings?.ingress_per_second ?? 100),
  };
}

interface Range {
  min: number;
  max: number;
  /** Seconds can have a fraction. */
  fraction?: boolean;
}

export const RANGES = {
  port: { min: 1, max: 65_535 },
  brokerPort: { min: 1, max: 65_535 },
  perSecond: { min: 1, max: 1000 },
  operation: { min: 2, max: 60, fraction: true },
  handshake: { min: 15, max: 300, fraction: true },
} satisfies Partial<Record<FieldName, Range>>;

export function rangeProblem(
  field: keyof typeof RANGES,
  raw: string,
): Problems {
  const { min, max, fraction }: Range = RANGES[field];
  const value = raw.trim() ? Number(raw) : Number.NaN;
  return value >= min && value <= max && (fraction || Number.isInteger(value))
    ? {}
    : {
        [field]: `Enter a ${fraction ? "" : "whole "}number from ${min} to ${max}.`,
      };
}

export const commonProblems = (draft: CommonDraft): Problems => ({
  ...(draft.name.trim() ? {} : { name: "Enter a name." }),
  ...(draft.networkId || draft.newNetwork.trim()
    ? {}
    : { network: "Enter a name for the new mesh group." }),
  ...rangeProblem("perSecond", draft.perSecond),
});
