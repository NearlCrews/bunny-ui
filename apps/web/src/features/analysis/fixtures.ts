import type {
  AvailabilityView,
  ChangeEvent,
  Fact,
  Part,
  RunView,
  Series,
  ThreadView,
  WeatherOrigin,
} from "../../shared/analysis-api";

// Everything here is fictional. The catalog and the tests show each state with it.
const HOURS = 24;
const at = (hour: number): string =>
  new Date(Date.UTC(2026, 11, 24, hour)).toISOString();
const window = { since: at(0), until: at(HOURS) };
const link = {
  transmitter: "fictional-ridge",
  receiver: "fictional-valley",
  evidence: "local_reception",
  source_id: "fictional-radio",
};
const site = { site_id: "fictional-site" };
const forecast: WeatherOrigin = {
  provider: "Open-Meteo",
  model: "ECMWF IFS",
  product: "forecast",
  cell: "10.0, 20.0",
  issued_at: at(-6),
  last_issued_at: at(12),
  acquired_at: at(13),
};
const say = (text: string): Part => ({ kind: "text", text });
const cite = (ref: string, text: string): Part => ({
  kind: "evidence",
  ref,
  text,
});

const fact = (changes: Partial<Fact>): Fact => ({
  id: "fact-1",
  metric: "snr_change",
  basis: "observed",
  value: -6.5,
  unit: "dB",
  subject: link,
  window,
  sample_count: 84,
  denominator: null,
  derivation: "The later median SNR minus the earlier median SNR.",
  ...changes,
});
const series = (
  id: string,
  changes: Partial<Series>,
  value: (hour: number) => number | null,
): Series => ({
  id,
  metric: "snr_median",
  basis: "observed",
  unit: "dB",
  subject: link,
  derivation: "The median of each hour.",
  points: Array.from({ length: HOURS }, (_, hour) => ({
    since: at(hour),
    until: at(hour + 1),
    value: value(hour),
    sample_count: 4,
  })),
  ...changes,
});
export const exampleSeries = [
  series("snr", {}, (hour) =>
    hour === 9 || hour === 10 ? null : (hour < 14 ? 7 : 1) + (hour % 3) / 2,
  ),
  series("rate", { metric: "receptions", unit: "count" }, (hour) =>
    hour === 9 || hour === 10 ? 0 : hour < 14 ? 6 : 3,
  ),
  series(
    "rain",
    {
      metric: "precipitation",
      basis: "forecast",
      unit: "mm",
      subject: site,
      weather: forecast,
    },
    (hour) => (hour >= 13 && hour < 20 ? 2.4 : 0),
  ),
] satisfies [Series, Series, Series];
export const exampleEvent: ChangeEvent = {
  id: "event-1",
  kind: "settings_changed",
  subject: { source_id: "fictional-radio" },
  at: at(14),
  until: null,
  before: "LongFast, 30 dBm",
  after: "LongFast, 20 dBm",
};

export const exampleRun: RunView = {
  id: "fictional-run",
  thread_id: "fictional-thread",
  position: 1,
  question: "Could weather help explain this link change?",
  state: "completed",
  code: null,
  model: "fictional/model",
  model_name: "Fictional model",
  created_at: at(24),
  started_at: at(24),
  finished_at: at(24),
  elapsed: null,
  removed: 0,
  cost: 12_300,
  reserved: 0,
  tool_calls: 2,
  problems: [],
  scope: {
    window,
    cutoff: at(24),
    filters: {},
    transmitter: link.transmitter,
    receiver: link.receiver,
  },
  turns: [
    {
      number: 1,
      state: "answered",
      bytes: 9_200,
      code: null,
      cost: 12_300,
      input_tokens: 2_600,
      output_tokens: 480,
      sent_at: at(24),
      answered_at: at(24),
      served_by: "Fictional provider",
    },
  ],
  results: [],
  limitations: [
    "At least one source did not collect for part of this time, or its state is unknown.",
    "The sources collected for a different share of the two periods. Compare rates, not totals.",
    "SNR exists only for packets that were received. It does not show missing packets.",
    "Packets close together in time are not independent, so no error range is shown.",
    "Weather values come from a model of a grid cell, not from a station at the node.",
  ],
  attributions: [
    "Weather data by Open-Meteo.com, from the ECMWF IFS forecast.",
  ],
  evidence: [
    {
      name: "E1",
      fact: fact({ parents: ["fact-2", "fact-3"] }),
    },
    {
      name: "E2",
      fact: fact({
        id: "fact-2",
        metric: "snr_median",
        value: 7.5,
        spread: [6.25, 8],
      }),
    },
    {
      name: "E3",
      fact: fact({
        id: "fact-3",
        metric: "snr_median",
        value: 1,
        sample_count: 31,
      }),
    },
    { name: "E4", event: exampleEvent },
    {
      name: "E5",
      fact: fact({
        id: "fact-5",
        metric: "precipitation",
        basis: "forecast",
        value: 16.8,
        unit: "mm",
        subject: site,
        sample_count: 24,
        derivation: "The sum of the hourly forecast.",
        weather: forecast,
      }),
    },
    ...exampleSeries.map((item, index) => ({
      name: `E${index + 6}`,
      series: item,
    })),
  ],
  answer: {
    summary: [
      { kind: "node", ref: link.transmitter, text: "Fictional Ridge" },
      say(" became weaker at the receiver by "),
      cite("E1", "6.5 dB"),
      say(". A radio setting changed at the same time."),
    ],
    evidence: ["E1", "E4"],
    findings: [
      {
        kind: "observed",
        text: [
          say("The median SNR changed by "),
          cite("E1", "-6.5 dB"),
          say("."),
        ],
        evidence: ["E1"],
        limits: [say("The later period has fewer samples.")],
        would_help: [],
      },
      {
        kind: "association",
        text: [say("The change began when the transmit power was lowered.")],
        evidence: ["E4"],
        limits: [],
        would_help: [],
      },
      {
        kind: "forecast_context",
        text: [
          say("The forecast had "),
          cite("E5", "16.8 mm"),
          say(" of precipitation."),
        ],
        evidence: ["E5"],
        limits: [say("A forecast is not a measurement.")],
        would_help: [],
      },
      {
        kind: "hypothesis",
        text: [say("The lower power may explain most of the change.")],
        evidence: ["E1", "E4"],
        limits: [say("Rain at the same time could add to it.")],
        would_help: [say("A dry day with the same settings.")],
      },
    ],
    cannot_conclude: [
      say("These records do not show why the power was lowered."),
    ],
    next_steps: [[say("Check the transmit power of the radio.")]],
    rule_template: "silent-node",
    rule_node_id: link.transmitter,
  },
};

export const exampleThread: ThreadView = {
  id: exampleRun.thread_id,
  created_at: at(24),
  updated_at: at(24),
  expires_at: at(24 * 91),
  aliases: [
    {
      alias: "Node-1",
      id: link.transmitter,
      kind: "node",
      name: "Fictional Ridge",
    },
    {
      alias: "Node-2",
      id: link.receiver,
      kind: "node",
      name: "Fictional Valley",
    },
    {
      alias: "Source-1",
      id: link.source_id,
      kind: "source",
      name: "Fictional radio",
    },
    { alias: "Site-1", id: site.site_id, kind: "site", name: "Fictional site" },
  ],
  runs: [exampleRun],
};

/** A run that has no answer yet, or that ended without one. */
export const unanswered = (
  state: RunView["state"],
  code: string | null = null,
): RunView => ({
  ...exampleRun,
  id: `fictional-${code ?? state}`,
  state,
  code,
  answer: null,
  finished_at: ["queued", "asking", "working"].includes(state)
    ? null
    : exampleRun.finished_at,
  elapsed: ["queued", "asking", "working"].includes(state) ? 75 : null,
});

export const exampleAvailability: AvailabilityView = {
  fixture_mode: false,
  provider: "OpenRouter",
  model: exampleRun.model,
  model_name: exampleRun.model_name,
  blocked: null,
  run_limit: 1_000_000,
  day_limit: 5_000_000,
  month_limit: 25_000_000,
  spent: { day: 12_300, month: 12_300 },
  now: at(24),
};
