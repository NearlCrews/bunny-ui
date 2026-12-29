import type {
  StorageConfiguration,
  StorageStatus,
  SummaryPage,
} from "../../../../../contracts/foundation-client/types.gen";

export type { StorageConfiguration, StorageStatus, SummaryPage };

export type StoragePressure = NonNullable<StorageStatus["pressure"]>;
export type StoragePressureStage = StoragePressure["stage"];
export type StorageUsage = NonNullable<StorageStatus["usage"]>;

export type SummaryMeasure = NonNullable<SummaryPage["measures"]>[number];
export type SummaryItem = NonNullable<SummaryPage["items"]>[number];
export type SummaryBucket = NonNullable<SummaryPage["buckets"]>[number];

export type SummaryFamily =
  | "receptions"
  | "signal"
  | "packets"
  | "active_nodes"
  | "telemetry"
  | "coverage";

export type SummaryGrain = "hourly" | "daily";

export type SummaryScope = "all";

export interface SummaryQueryParams {
  family: SummaryFamily;
  grain: SummaryGrain;
  since: string;
  until: string;
  scope?: SummaryScope;
  limit?: number;
  page_cursor?: string;
}

export interface StoragePolicyUpdate {
  revision: number;
  limit_bytes: number;
  minimum_free_bytes: number;
}

export type ExportKind =
  "nodes" | "traffic" | "receptions" | "links" | "summary";

export type ExportFormat = "csv" | "ndjson";

export interface ExportQueryParams {
  kind: ExportKind;
  format: ExportFormat;
  limit: number;
  since?: string;
  until?: string;
  family?: SummaryFamily;
  grain?: SummaryGrain;
  scope?: SummaryScope;
  page_cursor?: string;
}
