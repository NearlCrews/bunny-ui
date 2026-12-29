<script lang="ts">
  import { dateTime } from "../../shared/format";
  import type { StorageStatus } from "./contracts";
  import {
    DETAIL_DAYS,
    formatBytes,
    formatExactBytes,
    formatGrowthPerDay,
    formatProjectedDays,
    maintenanceStateLabel,
  } from "./format";

  let { status }: { status: StorageStatus } = $props();

  const usage = $derived(status.usage ?? null);
  const pressure = $derived(status.pressure);
  const bytes = (value: number | null | undefined): string =>
    value === null || value === undefined
      ? "Not measured"
      : `${formatBytes(value)} (${formatExactBytes(value)})`;
  /** Repeats and measurements still arrive while only they are limited. */
  const kept = (value: boolean): string =>
    value
      ? "Kept"
      : pressure.retain_detail
        ? "Kept for a short time"
        : "Not kept";
  const facts = $derived<[label: string, value: string, id?: string][]>([
    ["Database", bytes(usage?.database_bytes), "database"],
    ["Recovery log", bytes(usage?.wal_bytes)],
    ["Limit for both", bytes(status.policy.limit_bytes)],
    [
      "Free on the disk",
      bytes(pressure.free_space_known ? usage?.free_bytes : null),
      "free",
    ],
    ["Always kept free", bytes(status.policy.minimum_free_bytes)],
    ["Measured", usage ? dateTime(usage.measured_at) : "Not measured"],
    ["Grows by", formatGrowthPerDay(status.growth_bytes_per_day), "growth"],
    [
      "Full in about",
      formatProjectedDays(status.projected_days_remaining),
      "days",
    ],
    ["Reports", pressure.retain_detail ? "Kept" : "Not recorded now"],
    ["Repeats", kept(pressure.retain_duplicate_detail)],
    ["Measurements", kept(pressure.retain_optional_telemetry)],
    ["Raw packets", pressure.retain_raw ? "Kept" : "Not kept"],
    [
      "Single reports deleted up to",
      status.detail_floor ? dateTime(status.detail_floor) : "None deleted yet",
      "floor",
    ],
    [
      "Final totals",
      status.summary_final_until
        ? `${status.summary_final_since ? `${dateTime(status.summary_final_since)} to` : "Up to"} ${dateTime(status.summary_final_until)}`
        : "None yet",
      "final",
    ],
    [
      "Totals still to count",
      (status.pending_rollups ?? 0).toLocaleString("en-US"),
    ],
    [
      "Last cleanup",
      status.last_maintenance_at
        ? `${dateTime(status.last_maintenance_at)}, ${maintenanceStateLabel(status.maintenance_state ?? "unknown").toLowerCase()}`
        : "None yet",
    ],
    ["Version of these limits", String(status.policy.revision), "revision"],
  ]);
</script>

<section
  class="page-column"
  aria-labelledby="storage-details-heading"
  data-testid="storage-details"
  data-pressure-stage={pressure.stage}
>
  <h2 id="storage-details-heading">Details</h2>
  <dl class="fact-grid">
    {#each facts as [label, value, id] (label)}<div>
        <dt>{label}</dt>
        <dd data-testid={id && `storage-${id}`}>{value}</dd>
      </div>{/each}
  </dl>
  <p class="metadata">
    BunnyUI deletes single reports only after
    {status.policy.detail_days ?? DETAIL_DAYS} days, and only when their totals are
    final.
  </p>
</section>
