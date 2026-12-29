import {
  connectionLabel,
  dateTime,
  evidenceLabel,
  packetTypeLabel,
  pluralize,
  protocolName,
  sentenceCase,
} from "../../shared/format";
import { telemetryNameLabel } from "../../shared/telemetry-format";
import { fromLocalInput, toLocalInput } from "../../shared/time-input";
import { measureOf, shownNumber, type Units } from "../../shared/units";
import type {
  StoragePressureStage,
  StorageStatus,
  SummaryBucket,
  SummaryFamily,
  SummaryGrain,
  SummaryItem,
  SummaryMeasure,
} from "./contracts";
import {
  type ProposedLimits,
  type RestrictingStage,
  restrictionForLimits,
} from "./pressure";

/** A gigabyte on this page is a binary one. The details show exact bytes. */
export const GIGABYTE = 1_073_741_824;
export const DETAIL_DAYS = 90;
export const MAX_PAGE_LIMIT = 500;
export const DEFAULT_PAGE_LIMIT = 100;

const DECIMAL_NUMBER = new Intl.NumberFormat("en-US", {
  maximumFractionDigits: 2,
});
const DURATION_NUMBER = new Intl.NumberFormat("en-US", {
  maximumFractionDigits: 6,
});
const COMPACT_DECIMAL = new Intl.NumberFormat("en-US", {
  maximumFractionDigits: 1,
});
const INTEGER_NUMBER = new Intl.NumberFormat("en-US", {
  maximumFractionDigits: 0,
});

const UNSIGNED_DECIMAL_PATTERN = /^\d+(?:\.\d+)?$/;
const GRAIN_LENGTH: Record<SummaryGrain, number> = {
  hourly: 3_600_000,
  daily: 86_400_000,
};

export interface HistoryRange {
  since: string;
  until: string;
}

export interface FormattedMeasureCell {
  primary: string;
  detail: string;
  numeric: boolean;
}

const MORE_ROOM = "Raise the limit, or free some space on the disk.";
const PRESSURE_NOTICES: Partial<
  Record<StoragePressureStage, { title: string; text: string }>
> = {
  warning: { title: "Storage is almost full", text: MORE_ROOM },
  raw_limited: {
    title: "Storage is almost full",
    text: `BunnyUI no longer keeps raw packets, so a key that you add later cannot read them. ${MORE_ROOM}`,
  },
  detail_limited: {
    title: "BunnyUI keeps less than usual",
    text: `Repeats and measurements stay only for a short time, and raw packets are not kept. ${MORE_ROOM}`,
  },
  stopped: {
    title: "BunnyUI stopped recording",
    text: `The limit or the free space on the disk is reached. Reports from the last ${DETAIL_DAYS} days and all totals stay. ${MORE_ROOM}`,
  },
};

const LIMIT_EFFECTS: Record<RestrictingStage, string> = {
  raw_limited:
    "it no longer keeps raw packets, so a key that you add later cannot read them.",
  detail_limited:
    "it keeps repeats and measurements only for a short time, and no raw packets.",
  stopped: "it stops recording new reports.",
};

const MAINTENANCE_STATE_LABELS: Record<string, string> = {
  ok: "Completed",
  failed: "Needs attention",
  error: "Needs attention",
};

const FAMILY_META: Record<
  SummaryFamily,
  { label: string; description: string; usesScope: boolean }
> = {
  receptions: {
    label: "Receptions",
    description:
      "How often each connection heard something. One packet can count several times.",
    usesScope: false,
  },
  signal: {
    label: "Signal",
    description: "The best, the worst, and the spread of the signal.",
    usesScope: false,
  },
  packets: {
    label: "Packets",
    description: "Each packet counts once, however often it was heard.",
    usesScope: true,
  },
  active_nodes: {
    label: "Active radios",
    description:
      "How many different radios were heard. Do not add these numbers up.",
    usesScope: true,
  },
  telemetry: {
    label: "Telemetry",
    description: "The lowest and the highest values that radios reported.",
    usesScope: false,
  },
  coverage: {
    label: "Coverage",
    description: "How long each connection was up, and its gaps.",
    usesScope: false,
  },
};

export const SUMMARY_FAMILIES: readonly SummaryFamily[] = [
  "receptions",
  "signal",
  "packets",
  "active_nodes",
  "telemetry",
  "coverage",
];

const DIMENSION_LABELS: Record<string, string> = {
  network_id: "Mesh group",
  source_id: "Connection",
  evidence: "Evidence type",
  node_id: "Radio",
};

const CANONICAL_ID_DIMENSIONS = new Set(["network_id", "source_id", "node_id"]);

/** The names that the statistics service sends. Others show their own words. */
const MEASURE_META: Record<string, { label: string; unit?: string }> = {
  packets: { label: "Logical packets" },
  nodes: { label: "Active nodes" },
  dropped_count: { label: "Dropped records" },
  snr_count: { label: "Known SNR samples" },
  snr_sum: { label: "SNR sum", unit: "dB" },
  snr_min: { label: "Minimum SNR", unit: "dB" },
  snr_max: { label: "Maximum SNR", unit: "dB" },
  snr_bins: { label: "SNR bins", unit: "dB" },
  rssi_count: { label: "Known RSSI samples" },
  rssi_sum: { label: "RSSI sum", unit: "dBm" },
  rssi_min: { label: "Minimum RSSI", unit: "dBm" },
  rssi_max: { label: "Maximum RSSI", unit: "dBm" },
  rssi_bins: { label: "RSSI bins", unit: "dBm" },
  value_min: { label: "Minimum" },
  value_max: { label: "Maximum" },
  connected_us: { label: "Connected duration", unit: "s" },
  limited_us: { label: "Limited duration", unit: "s" },
  gap_us: { label: "Gap duration", unit: "s" },
  unknown_us: { label: "Unknown duration", unit: "s" },
  unrecorded_us: { label: "Unrecorded duration", unit: "s" },
  loss_us: { label: "Observation loss duration", unit: "s" },
};

const BUCKET_STATE_LABELS: Record<string, string> = {
  open: "Not final yet",
  provisional: "Not final yet",
  current: "In progress",
  pending: "Not counted yet",
};

const BUCKET_COMPLETENESS_LABELS: Record<string, string> = {
  detail_limited: "Only totals kept",
  loss_recorded: "Some reports lost",
  gap: "Gap",
};

/** What the person has to know, or null when BunnyUI keeps everything. */
export function pressureNotice(
  stage: string,
): { title: string; text: string } | null {
  return PRESSURE_NOTICES[stage as StoragePressureStage] ?? null;
}

export function maintenanceStateLabel(state: string): string {
  return MAINTENANCE_STATE_LABELS[state] ?? sentenceCase(state);
}

export function summaryFamilyLabel(family: string): string {
  const meta = (FAMILY_META as Record<string, { label: string } | undefined>)[
    family
  ];
  return meta?.label ?? sentenceCase(family);
}

export function summaryFamilyDescription(family: SummaryFamily): string {
  return FAMILY_META[family].description;
}

export function familyUsesScope(family: SummaryFamily): boolean {
  return FAMILY_META[family].usesScope;
}

export function formatBytes(bytes: number | null | undefined): string {
  if (
    bytes === null ||
    bytes === undefined ||
    !Number.isFinite(bytes) ||
    bytes < 0
  ) {
    return "Unknown";
  }
  if (bytes === 0) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB", "PB"];
  let value = bytes;
  let index = 0;
  while (value >= 1024 && index < units.length - 1) {
    value /= 1024;
    index += 1;
  }
  const unit = units[index] ?? "B";
  if (index === 0) return `${INTEGER_NUMBER.format(Math.round(value))} B`;
  const formatted =
    value >= 100 ? COMPACT_DECIMAL.format(value) : DECIMAL_NUMBER.format(value);
  return `${formatted} ${unit}`;
}

export function formatExactBytes(bytes: number | null | undefined): string {
  if (
    bytes === null ||
    bytes === undefined ||
    !Number.isFinite(bytes) ||
    bytes < 0
  ) {
    return "Unknown";
  }
  return `${INTEGER_NUMBER.format(Math.round(bytes))} bytes`;
}

export function toGigabytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) return "";
  const size = bytes / GIGABYTE;
  if (Number.isInteger(size)) return String(size);
  // Use the fewest decimals that convert back to the same saved byte count.
  let text = "";
  for (let digits = 4; digits <= 10; digits += 1) {
    text = size.toFixed(digits);
    if (Math.round(Number(text) * GIGABYTE) === bytes) break;
  }
  return text.replace(/\.?0+$/, "");
}

/** The bytes for what a person entered, or null when it is not a usable size. */
export function parseGigabytes(raw: string, minimum: 0 | 1): number | null {
  const text = raw.trim();
  if (!UNSIGNED_DECIMAL_PATTERN.test(text)) return null;
  const bytes = Math.round(Number(text) * GIGABYTE);
  return Number.isSafeInteger(bytes) && bytes >= minimum ? bytes : null;
}

export function usedBytes(status: StorageStatus | null): number | null {
  if (!status?.usage) return null;
  return status.usage.database_bytes + status.usage.wal_bytes;
}

export function usageSentence(
  used: number | null,
  limit: number,
  observed: boolean,
): string {
  const stop = `BunnyUI stops growing at ${formatBytes(limit)}.`;
  if (used !== null) return `${formatBytes(used)} used. ${stop}`;
  return observed
    ? `BunnyUI could not measure how much it uses. ${stop}`
    : stop;
}

export function formatGrowthPerDay(
  bytesPerDay: number | null | undefined,
): string {
  if (
    bytesPerDay === null ||
    bytesPerDay === undefined ||
    !Number.isFinite(bytesPerDay) ||
    bytesPerDay < 0
  ) {
    return "Too early to tell";
  }
  return `${formatBytes(bytesPerDay)} a day`;
}

export function formatProjectedDays(days: number | null | undefined): string {
  if (
    days === null ||
    days === undefined ||
    !Number.isFinite(days) ||
    days < 0
  ) {
    return "Too early to tell";
  }
  if (days === 0) return "0 days";
  if (days < 1) return "Less than 1 day";
  const rounded = Math.round(days * 10) / 10;
  if (rounded === 1) return "1 day";
  return `${COMPACT_DECIMAL.format(rounded)} days`;
}

/**
 * What new limits would change, from present measurements only. Returns null
 * when nothing was measured or the limits leave enough room.
 */
export function limitEffect(
  status: StorageStatus | null,
  proposed: ProposedLimits,
): { stage: RestrictingStage; text: string } | null {
  const found = restrictionForLimits(status?.usage, proposed);
  if (!found) return null;
  const measured = found.belowReserve
    ? `The disk has ${formatBytes(found.freeBytes)} free.`
    : `BunnyUI uses ${formatBytes(found.countedBytes)}.`;
  return {
    stage: found.stage,
    text: `${measured} With these limits, ${LIMIT_EFFECTS[found.stage]}`,
  };
}

const isoTime = (at: number): string =>
  new Date(at).toISOString().replace(".000Z", "Z");

/** The last seven full days. */
export function defaultRange(now = Date.now()): HistoryRange {
  const today = now - (now % GRAIN_LENGTH.daily);
  return {
    since: isoTime(today - 7 * GRAIN_LENGTH.daily),
    until: isoTime(today),
  };
}

/** The field values for a range: UTC days, where the last one counts too, or local hours. */
export function rangeFields(
  range: HistoryRange,
  grain: SummaryGrain,
): { from: string; to: string } {
  if (grain === "hourly")
    return { from: toLocalInput(range.since), to: toLocalInput(range.until) };
  return {
    from: range.since.slice(0, 10),
    to: isoTime(Date.parse(range.until) - 1).slice(0, 10),
  };
}

export function readRange(
  from: string,
  to: string,
  grain: SummaryGrain,
  maximum = 2400,
): { range: HistoryRange | null; fromError: string; toError: string } {
  const daily = grain === "daily";
  const length = GRAIN_LENGTH[grain];
  const read = (value: string): number => {
    const at = Date.parse(
      daily ? `${value}T00:00Z` : (fromLocalInput(value) ?? ""),
    );
    return at % length === 0 ? at : Number.NaN;
  };
  const since = read(from);
  const until = daily ? read(to) + length : read(to);
  const missing = daily ? "Choose a day." : "Choose a full hour.";
  const count = (until - since) / length;
  const fromError = Number.isNaN(since) ? missing : "";
  let toError = "";
  if (Number.isNaN(until)) toError = missing;
  else if (count < 1)
    toError = daily
      ? "Choose the first day or a later one."
      : "Choose a later hour.";
  else if (count > maximum)
    toError = `Choose at most ${INTEGER_NUMBER.format(maximum)} ${daily ? "days" : "hours"}.`;
  return {
    range:
      fromError || toError
        ? null
        : { since: isoTime(since), until: isoTime(until) },
    fromError,
    toError,
  };
}

export function dimensionLabel(key: string): string {
  return DIMENSION_LABELS[key] ?? sentenceCase(key);
}

export function formatDimensionValue(
  key: string,
  rawValue: string | undefined,
): { label: string; canonical: string | null } {
  if (rawValue === undefined || rawValue === "") {
    return { label: "Not specified", canonical: null };
  }
  if (CANONICAL_ID_DIMENSIONS.has(key)) {
    return { label: rawValue, canonical: rawValue };
  }
  let label = rawValue;
  switch (key) {
    case "protocol":
      label = protocolName(rawValue);
      break;
    case "connection":
      label = connectionLabel(rawValue);
      break;
    case "evidence":
      label = evidenceLabel(rawValue);
      break;
    case "packet_type":
      label = packetTypeLabel(rawValue);
      break;
    case "metric":
      label = telemetryNameLabel(rawValue);
      break;
    case "scope":
      label = rawValue === "all" ? "All meshes and connections" : rawValue;
      break;
  }
  return {
    label,
    canonical: label !== rawValue ? rawValue : null,
  };
}

export function measureLabel(measure: SummaryMeasure): string {
  const known = MEASURE_META[measure.name];
  if (!known) return sentenceCase(measure.name);
  return known.unit ? `${known.label} (${known.unit})` : known.label;
}

/** Says when the numbers of several times must not be added up. */
export function measureNote(measure: SummaryMeasure): string {
  if (measure.combination === "bins") return "Counts for each range";
  return measure.combination === "attribute" || measure.additive === true
    ? ""
    : "Do not add up";
}

/** A reading in the chosen units. The same row names the unit. */
function readingText(
  name: string,
  value: number,
  { measures: { unit, samples } }: SummaryItem,
  units: Units,
): string | null {
  const shown = typeof unit === "string" && measureOf(unit, units);
  if (!shown) return null;
  if (name === "value_min" || name === "value_max")
    return shownNumber(value, shown);
  // A sum of temperatures moves the start of the scale once for each sample.
  return name === "value_sum" && typeof samples === "number"
    ? shownNumber(value, shown, samples)
    : null;
}

export function formatMeasureValue(
  measure: SummaryMeasure,
  item: SummaryItem,
  units: Units,
): FormattedMeasureCell {
  const raw = item.measures[measure.name];
  if (raw === null || raw === undefined) {
    return { primary: "Unknown", detail: "", numeric: false };
  }
  if (Array.isArray(raw)) {
    const binnedTotal = raw.reduce(
      (sum, count) => sum + (Number.isFinite(count) ? count : 0),
      0,
    );
    const detailParts = [
      `Bins (${raw.length}): [${raw.map((count) => INTEGER_NUMBER.format(count)).join(", ")}]`,
    ];
    // The service counts every report. No bin contains an unknown value.
    const samples = item.measures.samples;
    if (typeof samples === "number") {
      const unknown = samples - binnedTotal;
      detailParts.push(
        `${INTEGER_NUMBER.format(binnedTotal)} binned of ${pluralize(samples, "sample")}${unknown > 0 ? ` (${INTEGER_NUMBER.format(unknown)} unknown)` : ""}`,
      );
    }
    return {
      primary: pluralize(binnedTotal, "binned sample"),
      detail: detailParts.join(" · "),
      numeric: false,
    };
  }
  if (typeof raw === "number") {
    if (!Number.isFinite(raw)) {
      return { primary: "Unknown", detail: "", numeric: false };
    }
    const reading = readingText(measure.name, raw, item, units);
    if (reading) return { primary: reading, detail: "", numeric: true };
    const unit = MEASURE_META[measure.name]?.unit;
    if (unit === "dB") {
      return {
        primary: `${raw >= 0 ? "+" : ""}${raw.toFixed(1)} dB`,
        detail: "",
        numeric: true,
      };
    }
    if (unit === "dBm") {
      return {
        primary: `${raw.toFixed(1)} dBm`,
        detail: "",
        numeric: true,
      };
    }
    if (unit === "s") {
      return {
        primary: `${DURATION_NUMBER.format(raw / 1_000_000)} s`,
        detail: "",
        numeric: true,
      };
    }
    const formatted = Number.isInteger(raw)
      ? INTEGER_NUMBER.format(raw)
      : DECIMAL_NUMBER.format(raw);
    return {
      primary: unit ? `${formatted} ${unit}` : formatted,
      detail: "",
      numeric: true,
    };
  }
  const symbol =
    measure.name === "unit" ? measureOf(raw, units)?.symbol : undefined;
  return { primary: symbol ?? raw, detail: "", numeric: false };
}

export function bucketStateLabel(bucket: SummaryBucket): string {
  const base = BUCKET_STATE_LABELS[bucket.state] ?? sentenceCase(bucket.state);
  if (bucket.state === "missing" || bucket.state === "unknown") return base;
  // A final summary is frozen, so changes recorded later are not part of it.
  if (bucket.state === "final" && bucket.late_changes > 0)
    return `${base}, with late changes`;
  return bucket.current ? base : `${base}, waits for an update`;
}

export function bucketCompletenessLabel(completeness: string): string {
  return BUCKET_COMPLETENESS_LABELS[completeness] ?? sentenceCase(completeness);
}

export function isBucketUncertainOrIncomplete(bucket: SummaryBucket): boolean {
  return (
    bucket.current !== true ||
    bucket.late_changes > 0 ||
    bucket.state !== "final" ||
    bucket.completeness !== "complete"
  );
}

/** The times of a range. A day range reads as days. */
export function rangeLabel(range: HistoryRange, grain: SummaryGrain): string {
  const { from, to } = rangeFields(range, grain);
  return grain === "daily"
    ? `${from} to ${to} (UTC)`
    : `${dateTime(range.since)} to ${dateTime(range.until)}`;
}

export function mergeSummaryBuckets(
  current: readonly SummaryBucket[],
  incoming: readonly SummaryBucket[],
): SummaryBucket[] {
  const bySince = new Map<string, SummaryBucket>();
  for (const bucket of current) bySince.set(bucket.since, bucket);
  for (const bucket of incoming) bySince.set(bucket.since, bucket);
  return [...bySince.values()];
}
