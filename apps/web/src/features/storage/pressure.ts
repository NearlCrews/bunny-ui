import type { StoragePolicyUpdate, StorageUsage } from "./contracts";

/** Pressure stages that restrict or stop new detail collection. */
export type RestrictingStage = "raw_limited" | "detail_limited" | "stopped";

export type ProposedLimits = Pick<
  StoragePolicyUpdate,
  "limit_bytes" | "minimum_free_bytes"
>;

export interface PolicyRestriction {
  stage: RestrictingStage;
  /** The limit threshold that measured storage reached, or null below 85%. */
  thresholdPercent: number | null;
  belowReserve: boolean;
  countedBytes: number;
  freeBytes: number | null;
}

export const STOP_THRESHOLD_PERCENT = 97;

const LIMIT_THRESHOLDS: ReadonlyArray<{
  percent: number;
  stage: RestrictingStage;
}> = [
  { percent: STOP_THRESHOLD_PERCENT, stage: "stopped" },
  { percent: 92, stage: "detail_limited" },
  { percent: 85, stage: "raw_limited" },
];

/**
 * Compare current measurements with proposed limits, using the same exact
 * integer thresholds as the service. Returns null when measurements are
 * unavailable or the proposal leaves detail collection unrestricted.
 */
export function restrictionForLimits(
  usage: StorageUsage | null | undefined,
  proposed: ProposedLimits,
): PolicyRestriction | null {
  if (!usage) return null;
  const countedBytes = usage.database_bytes + usage.wal_bytes;
  if (
    ![
      usage.database_bytes,
      usage.wal_bytes,
      countedBytes,
      proposed.limit_bytes,
    ].every(Number.isSafeInteger)
  )
    return null;

  const used = BigInt(countedBytes) * 100n;
  const limit = BigInt(proposed.limit_bytes);
  const reached = LIMIT_THRESHOLDS.find(
    ({ percent }) => used >= limit * BigInt(percent),
  );
  const freeBytes = usage.free_bytes ?? null;
  const belowReserve =
    freeBytes !== null && freeBytes < proposed.minimum_free_bytes;
  if (!reached && !belowReserve) return null;

  return {
    stage: belowReserve || !reached ? "stopped" : reached.stage,
    thresholdPercent: reached?.percent ?? null,
    belowReserve,
    countedBytes,
    freeBytes,
  };
}
