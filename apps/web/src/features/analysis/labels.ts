import type {
  AliasView,
  AnalysisResult,
  ChangeEvent,
  Exclusion,
  Fact,
  Payload,
  RunView,
  SourceCoverage,
  Subject,
  WeatherOrigin,
} from "../../shared/analysis-api";
import {
  dateTime,
  evidenceLabel,
  pluralize,
  sentenceCase,
} from "../../shared/format";
import {
  METRIC,
  type Measure,
  measureOf,
  shownDigits,
  type Units,
} from "../../shared/units";

/** Finds the present name of a node, a source, a network, or a weather site. */
export type Names = (id: string | null | undefined) => string;

export function namesFrom(
  items: ReadonlyArray<{ id: string; name: string | null }>,
): Names {
  const known = new Map(items.map((item) => [item.id, item.name]));
  return (id) => (id ? (known.get(id) ?? id) : "Unknown");
}

export const resultNames = (result: AnalysisResult): Names =>
  namesFrom([
    ...(result.nodes ?? []),
    ...(result.sources ?? []),
    ...(result.sites ?? []),
  ]);

export const aliasNames = (aliases: readonly AliasView[]): Names =>
  namesFrom(aliases);

type Metric = Fact["metric"];
type Unit = Fact["unit"];

/** The words of the service, which an answer uses too. */
const METRICS: Record<Metric, string> = {
  nodes_heard: "Radios heard",
  logical_packets: "Packets",
  receptions: "Receptions",
  excluded_observations: "Copies that do not count",
  link_directions: "Link directions with evidence",
  link_samples: "Distinct observations of the link",
  collection_share: "Time with collection",
  observations_lost: "Observations lost",
  snr_median: "Median SNR",
  snr_change: "Change of the median SNR",
  reception_rate: "Receptions per hour of collection",
  reception_rate_change: "Change of the receptions per hour",
  response_rate: "Requests that got a reply",
  typical_packets: "Typical packets per hour",
  packets_in_hour: "Packets in one hour",
  battery_level: "Average battery level",
  temperature: "Median air temperature",
  temperature_low: "Lowest air temperature",
  humidity: "Median relative humidity",
  pressure: "Median surface pressure",
  wind_speed: "Median wind speed",
  wind_gust: "Highest wind gust",
  precipitation: "Precipitation amount",
  solar_radiation: "Average solar radiation",
};
export const metricLabel = (metric: Metric): string => METRICS[metric];

/**
 * The words of the units with one system. The others come from the shared module.
 *
 * An answer is written in metric units, so the facts beside it use them too. That is the
 * default here. Only the facts without an answer follow the choice of the person.
 */
const UNITS: Partial<Record<Unit, string>> = {
  dB: "dB",
  ratio: "%",
  "per hour": "per hour",
  h: "hours",
  "%": "%",
  "W/m2": "W/m²",
};
export const unitLabel = (unit: Unit, units: Units = METRIC): string =>
  measureOf(unit, units)?.symbol ?? UNITS[unit] ?? "";

const SIGNED = new Set<Metric>([
  "snr_median",
  "snr_change",
  "reception_rate_change",
]);

/** The service writes a value into an answer with as many digits. */
const DECIMALS: Partial<Record<Unit, number>> = { count: 0, ratio: 1 };

function digitsOf(
  value: number,
  unit: Unit,
  measure: Measure | undefined,
): Intl.NumberFormatOptions {
  if (measure) return shownDigits(value, measure);
  // A small value never looks like zero.
  return value !== 0 && Math.abs(value) < 0.1
    ? { maximumSignificantDigits: 1 }
    : { maximumFractionDigits: DECIMALS[unit] ?? 2 };
}

export function amount(
  value: number,
  unit: Unit,
  { signed = false, units = METRIC }: { signed?: boolean; units?: Units } = {},
): string {
  const measure = measureOf(unit, units);
  const plain =
    measure?.toShown(value) ?? (unit === "ratio" ? value * 100 : value);
  const shown = plain.toLocaleString("en-US", {
    ...digitsOf(plain, unit, measure),
    signDisplay: signed ? "exceptZero" : "negative",
  });
  const label = unit === "h" && shown === "1" ? "hour" : unitLabel(unit, units);
  return label ? `${shown}${label === "%" ? "" : " "}${label}` : shown;
}
export const factValue = (fact: Fact, units?: Units): string =>
  amount(fact.value, fact.unit, { signed: SIGNED.has(fact.metric), units });

/** The share of the time in which a source is known to have collected. */
export function collected(item: SourceCoverage): string {
  const known = item.connected_seconds + item.limited_seconds;
  const total = known + item.gap_seconds + item.unknown_seconds;
  if (!total || (!known && item.unknown_seconds)) return "Unknown";
  const share = amount(known / total, "ratio");
  return item.unknown_seconds ? `At least ${share}` : share;
}

/** Name what a value is about. A link always shows its direction. */
export function subjectLabel(subject: Subject, names: Names): string {
  if (subject.transmitter)
    return `${names(subject.transmitter)} → ${names(subject.receiver)}${subject.setup ? ` (radio setup ${subject.setup})` : ""}`;
  const id =
    subject.node_id ??
    subject.site_id ??
    subject.source_id ??
    subject.network_id;
  return id ? names(id) : "This scope";
}

export function subjectNotes(subject: Subject, names: Names): string[] {
  return [
    subject.evidence && evidenceLabel(subject.evidence),
    subject.reporter && `Reported by ${names(subject.reporter)}`,
    subject.source_id &&
      (subject.transmitter || subject.node_id) &&
      `Connection: ${names(subject.source_id)}`,
    subject.settings && `Radio settings: ${subject.settings}`,
  ].filter((note): note is string => Boolean(note));
}

/** What the value counts, so that nobody takes a few samples for a trend. */
export function sampleNote(fact: Fact): string {
  const samples = pluralize(fact.sample_count, "sample");
  if (fact.denominator == null) return samples;
  const time = amount(fact.denominator / 3600, "h");
  switch (fact.metric) {
    case "response_rate":
      return `${fact.sample_count.toLocaleString("en-US")} of ${pluralize(fact.denominator, "request")}`;
    case "collection_share":
      return `${amount(fact.sample_count / 3600, "h")} of known collection in ${time}`;
    default:
      return `${samples} in ${time}`;
  }
}

const PRODUCTS: Record<string, string> = {
  forecast: "Forecast",
  reanalysis: "Weather history (reanalysis)",
};
export const productLabel = (product: string): string =>
  PRODUCTS[product] ?? sentenceCase(product);

export function originNotes(origin: WeatherOrigin): string[] {
  const last = origin.last_issued_at;
  return [
    `${productLabel(origin.product)}, ${origin.model} from ${origin.provider}`,
    `Grid cell near ${origin.cell}`,
    origin.issued_at &&
      (last && last !== origin.issued_at
        ? `Issued between ${dateTime(origin.issued_at)} and ${dateTime(last)}`
        : `Issued ${dateTime(origin.issued_at)}`),
    `Received ${dateTime(origin.acquired_at)}`,
  ].filter((note): note is string => Boolean(note));
}

/** Effective settings can change without changing the preset name. */
function settingsText({ before, after }: ChangeEvent, about: string): string {
  if (before === after)
    return before === "other"
      ? `The custom radio settings of ${about} changed.`
      : `The radio settings of ${about} changed, with the same preset ${before}.`;
  const [from, to] = [before, after].map((name) =>
    name === "other" ? "custom settings" : name,
  );
  return `The radio settings of ${about} changed from ${from} to ${to}.`;
}

/** One complete sentence for each kind of event. */
export function eventText(
  event: ChangeEvent,
  names: Names,
  units?: Units,
): string {
  const about = subjectLabel(event.subject, names);
  const value =
    event.amount == null || event.unit == null
      ? ""
      : amount(event.amount, event.unit, { units });
  switch (event.kind) {
    case "collection_stopped":
      return `${about} did not collect for ${value}.`;
    case "observations_lost":
      return `${about} lost ${value} observations before they were stored.`;
    case "settings_changed":
      return settingsText(event, about);
    case "radio_replaced":
      return `${about} uses another radio.`;
    case "source_reconfigured":
      return `The configuration of ${about} changed.`;
    case "link_appeared":
      return `${about} has evidence only in the later period.`;
    case "link_not_seen":
      return `${about} has evidence only in the earlier period.`;
    case "node_appeared":
      return `${about} was heard only in the later period.`;
    case "node_not_heard":
      return `${about} was heard only in the earlier period.`;
    case "node_moved":
      return `${about} moved ${value}.`;
  }
}

const EXCLUSIONS: Record<Exclusion["reason"], string> = {
  settings_changed: "The radio settings changed, so the values do not compare.",
  only_one_period: "Only one of the two periods has values.",
  too_few_samples: "There are too few samples.",
  no_collection:
    "In at least one period, less than one hour of collection is confirmed.",
  settings_unknown:
    "The radio settings are not fully recorded, so a change could be hidden.",
  receivers_changed:
    "The packets came through other receivers or in another way, so the rates do not compare.",
};
export const exclusionText = (reason: Exclusion["reason"]): string =>
  EXCLUSIONS[reason];

const MAX_EXCLUSIONS = 50;
/** The number of exclusions, which is not their total when the service cut the list. */
export function exclusionCount(result: AnalysisResult): string {
  const count = result.exclusions?.length ?? 0;
  return result.truncated && count === MAX_EXCLUSIONS
    ? `first ${count}`
    : count.toLocaleString("en-US");
}

/** Why a question cannot start now. */
const BLOCKED: Record<string, string> = {
  permission_denied: "Your account cannot send questions to an AI provider.",
  provider_not_configured: "No AI provider is set up yet.",
  analysis_disabled: "Questions to the AI provider are turned off.",
  provider_key_unusable: "The key of the AI provider cannot be used.",
  analysis_budget_exhausted:
    "The spending limit for this day or month is used up.",
  analysis_storage_limited:
    "The disk is almost full, so new questions are not stored.",
};
export const blockedText = (code: string): string =>
  BLOCKED[code] ?? "Questions cannot be sent at this time.";

/** Why a run ended without an answer, and what to do next. */
const ENDED: Record<string, string> = {
  ...BLOCKED,
  canceled:
    "You canceled this question. A request that was already sent may still cost money.",
  analysis_answer_refused:
    "The answer did not pass BunnyUI's checks against the calculated facts, so it is not shown. The facts are below.",
  analysis_no_answer:
    "The AI did not finish an answer. The calculated facts are below.",
  analysis_timed_out:
    "The question took longer than five minutes. The calculated facts are below.",
  analysis_run_budget_reached:
    "The question reached its cost limit before an answer. The calculated facts are below.",
  analysis_access_changed:
    "Your session ended or your access changed while the question was running, so it stopped.",
  analysis_restored:
    "BunnyUI was restored from a backup while this question was open. It counts at its highest cost, because it may have been sent.",
  analysis_failed: "BunnyUI could not finish this question. Ask it again.",
  model_timed_out:
    "The AI provider did not reply in time. The request may still cost money.",
  model_unreachable: "The AI provider could not be reached. Try again later.",
  model_unavailable:
    "No service at the AI provider meets your privacy rules right now. Try again later.",
  model_rate_limited:
    "The AI provider is limiting requests. Try again in a few minutes.",
  provider_overloaded: "The AI provider is overloaded. Try again later.",
  model_outcome_unknown:
    "BunnyUI does not know whether the AI replied. The request may still cost money, and it was not sent again.",
  model_request_invalid: "The AI provider did not accept the request.",
  model_request_refused: "The AI provider refused the request.",
  model_failed: "The AI provider reported an error. Try again later.",
  provider_key_refused:
    "The AI provider refused the key. An administrator can check it.",
  provider_credit_exhausted:
    "The account at the AI provider has no credit left.",
};
export const endedText = (code: string | null | undefined): string =>
  (code && ENDED[code]) || "The question ended without an answer.";

/** The demonstration names a model, but it never asks it. */
export const SCRIPTED =
  "This demonstration answers with a script. Nothing leaves BunnyUI.";

type Sent = Pick<Payload, "code" | "sent_at">;
const mayHaveLeft = (item: Sent): boolean =>
  item.code === "model_outcome_unknown";
/** The requests that left BunnyUI, or that may have left. */
export const sentOnly = <T extends Sent>(items: readonly T[]): T[] =>
  items.filter((item) => item.sent_at !== null || mayHaveLeft(item));
export const requestLabel = (item: Payload): string =>
  `Request ${item.number}${mayHaveLeft(item) ? ", which may have left" : ""}`;
/** How many requests left BunnyUI. */
export function sentText(turns: readonly Sent[]): string {
  const sent = sentOnly(turns);
  const unsure = sent.filter(mayHaveLeft).length;
  if (!sent.length) return "No request left BunnyUI.";
  return `${pluralize(sent.length, "request")}${unsure ? `, of which ${unsure} may not have left` : ""}. A request without a reported cost counts at its highest price.`;
}

/** The real step of a run. Nothing here claims to show what the AI thinks. */
export function stageText(run: RunView): string {
  switch (run.state) {
    case "queued":
      return "Waiting to send the facts";
    case "asking":
      return run.turns.length > 1
        ? `Waiting for the AI, request ${run.turns.length}`
        : "Waiting for the AI";
    case "working":
      return "Calculating facts and checking the answer";
    case "completed":
      return "Answer ready";
    case "canceled":
      return "Canceled";
    default:
      return "Ended without an answer";
  }
}

const ACTIVE = new Set<RunView["state"]>(["queued", "asking", "working"]);
export const isActive = (run: { state: RunView["state"] }): boolean =>
  ACTIVE.has(run.state);

/** Amounts are millionths of a US dollar. A small amount never looks like zero. */
export function money(micros: number): string {
  const dollars = micros / 1_000_000;
  if (micros > 0 && dollars < 0.01) return "less than $0.01";
  return dollars.toLocaleString("en-US", {
    style: "currency",
    currency: "USD",
  });
}

const WEATHER: Record<string, string> = {
  weather_request_refused: "Open-Meteo refused the request.",
  weather_unreachable: "Open-Meteo could not be reached.",
  weather_unavailable: "Open-Meteo is not available at this time.",
  weather_rate_limited: "Open-Meteo is limiting requests.",
  weather_not_ready: "The newest weather is not published yet.",
  weather_answer_invalid: "Open-Meteo sent values that cannot be used.",
  weather_storage_limited: "The disk is almost full.",
  weather_storage_full: "The space for weather is used up.",
};
export const weatherText = (code: string): string =>
  WEATHER[code] ?? "The last weather request failed.";

export function threadStateText(state: RunView["state"]): string {
  if (isActive({ state })) return "In progress";
  if (state === "completed") return "Answered";
  return state === "canceled" ? "Canceled" : "No answer";
}
