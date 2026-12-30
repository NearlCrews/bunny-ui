import type { FleetRadio } from "../../../../../contracts/foundation-client/types.gen";
import { connectionLabel, dateTime } from "../../shared/format";
import { sourceStateLabel } from "../../shared/record-labels";

type Source = FleetRadio["sources"][number];

export function pathLabel(source: Source): string {
  const transport = connectionLabel(source.transport);
  const relayed =
    source.via_mqtt && source.transport !== "mqtt" ? ", via MQTT" : "";
  return source.kind === "connection"
    ? `${source.source_name} (${transport}, ${source.state ? sourceStateLabel(source.state) : "state unknown"})`
    : `Observed via ${source.source_name} (${transport}${relayed})`;
}

export const reportedTime = (at: string | null | undefined): string =>
  at ? dateTime(at) : "Unknown";

export function firmwareLabel(radio: FleetRadio): string {
  const versions = [
    ...new Set(radio.firmware_reports.map((item) => item.version)),
  ];
  return versions.length > 1 ? "Reports differ" : (versions[0] ?? "Unknown");
}

export function fleetQuery(fields: Record<string, string | undefined>): string {
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(fields))
    if (value?.trim()) query.set(key, value.trim());
  return query.toString();
}
