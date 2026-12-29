import type { StorageStatus, SummaryPage } from "./contracts";
import { GIGABYTE } from "./format";

export interface StorageCatalogStory {
  id: string;
  label: string;
  description: string;
  status: StorageStatus;
}

export function storageStatusNormal(): StorageStatus {
  return {
    policy: {
      revision: 3,
      limit_bytes: 20 * GIGABYTE,
      minimum_free_bytes: 1 * GIGABYTE,
      detail_days: 90,
    },
    pressure: {
      stage: "normal",
      retain_raw: true,
      retain_duplicate_detail: true,
      retain_optional_telemetry: true,
      retain_detail: true,
      free_space_known: true,
    },
    usage: {
      measured_at: "2026-12-23T12:00:00Z",
      database_bytes: 4_509_715_660,
      wal_bytes: 268_435_456,
      free_bytes: 52_076_478_464,
    },
    detail_floor: null,
    summary_final_since: "2026-09-24T00:00:00Z",
    summary_final_until: "2026-12-23T00:00:00Z",
    pending_rollups: 0,
    last_maintenance_at: "2026-12-23T11:30:00Z",
    maintenance_state: "idle",
    note: "Fictional.",
    growth_bytes_per_day: 268_435_456,
    projected_days_remaining: 61.5,
  };
}

export function storageStatusRestricted(): StorageStatus {
  return {
    policy: {
      revision: 5,
      limit_bytes: 10 * GIGABYTE,
      minimum_free_bytes: 1 * GIGABYTE,
      detail_days: 90,
    },
    pressure: {
      stage: "detail_limited",
      retain_raw: false,
      retain_duplicate_detail: false,
      retain_optional_telemetry: false,
      retain_detail: true,
      free_space_known: true,
    },
    usage: {
      measured_at: "2026-12-23T12:00:00Z",
      database_bytes: 8_912_896_000,
      wal_bytes: 671_088_640,
      free_bytes: 2_684_354_560,
    },
    detail_floor: "2026-09-24T00:00:00Z",
    summary_final_since: "2026-09-24T00:00:00Z",
    summary_final_until: "2026-12-22T00:00:00Z",
    pending_rollups: 2,
    last_maintenance_at: "2026-12-23T11:45:00Z",
    maintenance_state: "idle",
    note: "Fictional.",
    growth_bytes_per_day: 536_870_912,
    projected_days_remaining: 2.1,
  };
}

export function storageStatusStopped(): StorageStatus {
  return {
    policy: {
      revision: 6,
      limit_bytes: 8 * GIGABYTE,
      minimum_free_bytes: 2 * GIGABYTE,
      detail_days: 90,
    },
    pressure: {
      stage: "stopped",
      retain_raw: false,
      retain_duplicate_detail: false,
      retain_optional_telemetry: false,
      retain_detail: false,
      free_space_known: true,
    },
    usage: {
      measured_at: "2026-12-23T12:00:00Z",
      database_bytes: 8_053_063_680,
      wal_bytes: 644_245_094,
      free_bytes: 1_610_612_736,
    },
    detail_floor: "2026-09-24T00:00:00Z",
    summary_final_since: "2026-09-24T00:00:00Z",
    summary_final_until: "2026-12-22T00:00:00Z",
    pending_rollups: 4,
    last_maintenance_at: "2026-12-23T11:55:00Z",
    maintenance_state: "degraded",
    note: "Fictional.",
    growth_bytes_per_day: 536_870_912,
    projected_days_remaining: 0,
  };
}

export function storageStatusUnknown(): StorageStatus {
  return {
    policy: {
      revision: 2,
      limit_bytes: 20 * GIGABYTE,
      minimum_free_bytes: 1 * GIGABYTE,
      detail_days: 90,
    },
    pressure: {
      stage: "unknown",
      retain_raw: true,
      retain_duplicate_detail: true,
      retain_optional_telemetry: true,
      retain_detail: true,
      free_space_known: false,
    },
    usage: null,
    detail_floor: null,
    summary_final_since: null,
    summary_final_until: null,
    pending_rollups: 1,
    last_maintenance_at: null,
    maintenance_state: "unknown",
    note: "Fictional.",
    growth_bytes_per_day: null,
    projected_days_remaining: null,
  };
}

export function storageStatusSummaryOnly(): StorageStatus {
  return {
    policy: {
      revision: 4,
      limit_bytes: 12 * GIGABYTE,
      minimum_free_bytes: 1 * GIGABYTE,
      detail_days: 90,
    },
    pressure: {
      stage: "raw_limited",
      retain_raw: false,
      retain_duplicate_detail: true,
      retain_optional_telemetry: true,
      retain_detail: true,
      free_space_known: false,
    },
    usage: {
      measured_at: "2026-12-23T12:00:00Z",
      database_bytes: 9_663_676_416,
      wal_bytes: 134_217_728,
      free_bytes: null,
    },
    detail_floor: "2026-12-10T00:00:00Z",
    summary_final_since: "2026-09-24T00:00:00Z",
    summary_final_until: "2026-12-22T00:00:00Z",
    pending_rollups: 0,
    last_maintenance_at: "2026-12-23T10:00:00Z",
    maintenance_state: "completed",
    note: "Fictional.",
    growth_bytes_per_day: null,
    projected_days_remaining: null,
  };
}

export function storageCatalogFixtures(): StorageCatalogStory[] {
  return [
    {
      id: "normal",
      label: "Normal",
      description: "Within the limits, with nothing deleted.",
      status: storageStatusNormal(),
    },
    {
      id: "restricted",
      label: "Restricted (detail limited)",
      description: "Almost full. Repeats, measurements, and raw packets stop.",
      status: storageStatusRestricted(),
    },
    {
      id: "stopped",
      label: "Stopped (detail paused)",
      description: "Full. Recording stopped, and recent reports stay.",
      status: storageStatusStopped(),
    },
    {
      id: "unavailable",
      label: "Unavailable (unknown usage)",
      description: "Sizes that nobody could read are unknown, not zero.",
      status: storageStatusUnknown(),
    },
    {
      id: "summary-only",
      label: "Summary-only retired floor",
      description: "Old reports are deleted, and their totals stay.",
      status: storageStatusSummaryOnly(),
    },
  ];
}

export function summaryPageFixture(): SummaryPage {
  return {
    cursor: "fictional-summary-cursor-1",
    interpretation_version: 1,
    family: "active_nodes",
    grain: "daily",
    scope: "all",
    range: {
      since: "2026-12-16T00:00:00Z",
      until: "2026-12-23T00:00:00Z",
    },
    dimensions: ["network_id", "protocol"],
    measures: [{ name: "nodes", combination: "distinct", additive: false }],
    items: [
      {
        bucket_start: "2026-12-21T00:00:00Z",
        dimensions: {
          network_id: "fixture-meshtastic",
          protocol: "meshtastic",
        },
        measures: { nodes: 14 },
      },
      {
        bucket_start: "2026-12-22T00:00:00Z",
        dimensions: {
          network_id: "fixture-meshtastic",
          protocol: "meshtastic",
        },
        measures: { nodes: 16 },
      },
    ],
    buckets: [
      {
        since: "2026-12-21T00:00:00Z",
        until: "2026-12-22T00:00:00Z",
        state: "final",
        completeness: "complete",
        current: true,
        computed_at: "2026-12-22T00:15:00Z",
        finalized_at: "2026-12-22T01:00:00Z",
        late_changes: 0,
      },
      {
        since: "2026-12-22T00:00:00Z",
        until: "2026-12-23T00:00:00Z",
        state: "provisional",
        completeness: "partial",
        current: true,
        computed_at: "2026-12-23T00:05:00Z",
        finalized_at: null,
        late_changes: 2,
      },
    ],
    next_cursor: null,
    changed_since_start: false,
    note: "Fictional.",
  };
}
