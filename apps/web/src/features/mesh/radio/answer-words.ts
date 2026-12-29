import type { Command } from "../../../shared/command-api";
import { pluralize } from "../../../shared/format";
import {
  formatTelemetryMetric,
  telemetryNameLabel,
} from "../../../shared/telemetry-format";
import type { Units } from "../../../shared/units";
import { type RoutePath, routeSignals, routeWords } from "../packets/movements";
import { signalWords } from "../radio-words";
import { hopId } from "./request-words";

type Evidence = NonNullable<Command["evidence"]>[number];

export interface AnswerLine {
  text: string;
  /** A part of the line above it. */
  detail?: boolean;
}

const detail = (text: string): AnswerLine => ({ text, detail: true });

/** The answered route in both directions, with the signal of each hop. */
function routeLines(
  { request }: Pick<Command, "request">,
  route: NonNullable<Evidence["traceroute"]>,
  nameOf: (id: string) => string,
): AnswerLine[] {
  const direction = (
    label: string,
    hops: readonly number[] = [],
    signals: readonly (number | null)[] = [],
    mqtt: readonly boolean[] = [],
    ends: readonly [string, string],
  ): AnswerLine[] => {
    // The last hop of a full route has a signal too. Without it, the end is not proven.
    const complete = signals.length === hops.length + 1;
    const path: RoutePath = {
      direction: "forward",
      complete,
      nodes: [ends[0], ...hops.map(hopId), ...(complete ? [ends[1]] : [])],
      snr_db: complete ? [...signals] : [],
      mqtt: complete ? [...mqtt] : [],
    };
    return [
      { text: `${label}: ${routeWords(path, nameOf)}` },
      ...routeSignals(path, nameOf).map(({ text }) => detail(text)),
    ];
  };
  const asker = request.radio.physical_id;
  const target = request.target.native_id;
  const back = route.reverse?.length || route.reverse_snr_db?.length;
  return [
    ...direction(
      "There",
      route.forward,
      route.forward_snr_db,
      route.forward_mqtt,
      [asker, target],
    ),
    ...(back
      ? direction(
          "Back",
          route.reverse,
          route.reverse_snr_db,
          route.reverse_mqtt,
          [target, asker],
        )
      : [{ text: "Back: unknown" }]),
  ];
}

/** What another radio answered, in words. */
export function answerLines(
  command: Pick<Command, "request" | "evidence" | "state">,
  nameOf: (id: string) => string,
  units: Units,
): AnswerLine[] {
  if (command.state !== "completed") return [];
  const reply = command.evidence?.find((item) => item.kind === "reply");
  if (reply?.traceroute) return routeLines(command, reply.traceroute, nameOf);
  if (!reply || reply.packet_type === "traceroute") return [];
  const { answer } = reply;
  // Earlier versions kept only that an answer came.
  if (!answer) return [detail("The reply was not saved. Ask again to see it.")];
  switch (command.request.operation) {
    case "request_neighbor_info": {
      const heard = [...(answer.neighbors ?? [])]
        // Firmware sends zero also for a signal that it does not have.
        .map(({ native_id, snr_db }) => ({ native_id, snr: snr_db || null }))
        .sort((a, b) => (b.snr ?? -Infinity) - (a.snr ?? -Infinity));
      if (!heard.length)
        return [{ text: "It listed no radios that it hears." }];
      return [
        { text: `It hears ${pluralize(heard.length, "radio")}:` },
        ...heard.map(({ native_id, snr }) => {
          const id = hopId(native_id);
          return detail(
            `${id ? nameOf(id) : "An unknown radio"}: ${signalWords(snr)}`,
          );
        }),
      ];
    }
    case "request_node_info":
      return [
        {
          text: answer.name
            ? `Its name is ${answer.name}.`
            : "It replied without a name.",
        },
      ];
    case "request_position":
      return [
        {
          text: answer.has_position
            ? "It sent its position. Open Place on the map to see it."
            : "It replied without a position.",
        },
      ];
    case "request_telemetry":
      return answer.telemetry?.length
        ? answer.telemetry.map((metric) => ({
            text: `${telemetryNameLabel(metric.name)}: ${formatTelemetryMetric(metric, units).display}`,
          }))
        : [{ text: "It replied without any values." }];
    default:
      return [];
  }
}
