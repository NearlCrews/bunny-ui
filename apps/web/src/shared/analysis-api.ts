import type {
  AnalysisResult,
  AvailabilityView,
  Payload,
  PreviewView,
  ProviderInput,
  QuestionInput,
  RunView,
  SettingsView,
  ThreadSummary,
  ThreadView,
} from "../../../../contracts/foundation-client/types.gen";
import { request, write } from "./api";

export type {
  AliasView,
  AnalysisResult,
  AnswerView,
  AvailabilityView,
  ChangeEvent,
  EvidenceView,
  Exclusion,
  Fact,
  FindingView,
  KeyStatus,
  Part,
  Payload,
  Point,
  PreviewView,
  ProviderInput,
  QuestionInput,
  RunScope,
  RunView,
  Series,
  SettingsView,
  SourceCoverage,
  Subject,
  ThreadSummary,
  ThreadView,
  TurnView,
  WeatherOrigin,
} from "../../../../contracts/foundation-client/types.gen";

const runPath = (id: string): string =>
  `/analysis/runs/${encodeURIComponent(id)}`;
const threadPath = (id: string): string =>
  `/analysis/threads/${encodeURIComponent(id)}`;

/** The calculations that need no model. */
export type Calculation =
  "snapshot" | "links" | "comparison" | "changes" | "patterns" | "weather";

export const analysisApi = {
  availability: (signal?: AbortSignal) =>
    request<AvailabilityView>("/analysis/availability", { signal }),
  calculate: (
    name: Calculation,
    query: URLSearchParams,
    signal?: AbortSignal,
  ) => request<AnalysisResult>(`/analysis/${name}?${query}`, { signal }),
  preview: (body: QuestionInput) =>
    request<PreviewView>("/analysis/preview", write("POST", body)),
  start: (preview_id: string) =>
    request<RunView>("/analysis/runs", write("POST", { preview_id })),
  run: (id: string, signal?: AbortSignal) =>
    request<RunView>(runPath(id), { signal }),
  cancel: (id: string) =>
    request<RunView>(`${runPath(id)}/cancel`, write("POST")),
  payloads: (id: string, signal?: AbortSignal) =>
    request<Payload[]>(`${runPath(id)}/payloads`, { signal }),
  threads: (signal?: AbortSignal) =>
    request<ThreadSummary[]>("/analysis/threads", { signal }),
  thread: (id: string, signal?: AbortSignal) =>
    request<ThreadView>(threadPath(id), { signal }),
  deleteThread: (id: string) => request<void>(threadPath(id), write("DELETE")),
  provider: (signal?: AbortSignal) =>
    request<SettingsView>("/analysis/provider", { signal }),
  saveProvider: (body: ProviderInput, key: string) =>
    request<SettingsView>("/analysis/provider", write("PUT", body, key)),
  storeKey: (body: { key: string; revision: number }, key: string) =>
    request<SettingsView>("/analysis/provider/key", write("PUT", body, key)),
  deleteKey: (revision: number, key: string) =>
    request<SettingsView>(
      `/analysis/provider/key?revision=${revision}`,
      write("DELETE", undefined, key),
    ),
};
