import { sentenceCase } from "./format";
import { measured, measureOf, type Units } from "./units";

const METRIC_NUMBER = new Intl.NumberFormat("en-US", {
  maximumFractionDigits: 6,
});
const PERCENT_NUMBER = new Intl.NumberFormat("en-US", {
  maximumFractionDigits: 2,
});

const RATIO_PERCENT_METRICS = new Set([
  "channel_utilization",
  "air_util_tx",
  "relative_humidity",
]);

const TELEMETRY_NAME_LABELS: Record<string, string> = {
  battery_level: "Battery charge",
  external_power: "Power source",
  air_util_tx: "Transmit airtime utilization",
  pressure: "Barometric pressure",
  ch1_voltage: "Channel 1 voltage",
  ch2_voltage: "Channel 2 voltage",
  ch3_voltage: "Channel 3 voltage",
  ch1_current: "Channel 1 current",
  ch2_current: "Channel 2 current",
  ch3_current: "Channel 3 current",
};

export interface TelemetryMetricInput {
  name: string;
  value: number | null;
  unit: string;
}

export interface FormattedTelemetryValue {
  display: string;
  detail?: string;
  unit: string;
}

export function formatTelemetryMetric(
  metric: TelemetryMetricInput,
  units: Units,
): FormattedTelemetryValue {
  const { name, value, unit } = metric;
  if (value === null || !Number.isFinite(value)) {
    return { display: "Unknown", unit };
  }
  if (name === "external_power") {
    if (value > 0) {
      return {
        display: "External power",
        detail: "Battery charge unknown",
        unit,
      };
    }
    return { display: "Not on external power", unit };
  }
  if (unit === "bool") {
    return { display: value !== 0 ? "Yes" : "No", unit };
  }
  if (name === "battery_level") {
    if (unit === "1") {
      if (value < 0) return { display: "Unknown", unit };
      if (value > 1) {
        return {
          display: "External power",
          detail: "Battery charge unknown",
          unit,
        };
      }
      return { display: `${PERCENT_NUMBER.format(value * 100)}%`, unit: "%" };
    }
    if (unit === "%") {
      if (value < 0) return { display: "Unknown", unit };
      if (value > 100) {
        return {
          display: "External power",
          detail: "Battery charge unknown",
          unit,
        };
      }
      return { display: `${PERCENT_NUMBER.format(value)}%`, unit: "%" };
    }
  }
  if (unit === "1") {
    if (RATIO_PERCENT_METRICS.has(name)) {
      return { display: `${PERCENT_NUMBER.format(value * 100)}%`, unit: "%" };
    }
    return { display: METRIC_NUMBER.format(value), unit };
  }
  const shown = measured(value, unit, units);
  if (shown)
    return { display: shown, unit: measureOf(unit, units)?.symbol ?? unit };
  return {
    display: unit
      ? `${METRIC_NUMBER.format(value)} ${unit}`
      : METRIC_NUMBER.format(value),
    unit,
  };
}

export function telemetryNameLabel(name: string): string {
  return TELEMETRY_NAME_LABELS[name] ?? sentenceCase(name);
}
