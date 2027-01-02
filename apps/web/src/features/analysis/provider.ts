import type { ProviderInput, SettingsView } from "../../shared/analysis-api";
import { sentenceCase } from "../../shared/format";

const LABELS: Record<string, string> = {
  missing: "No key yet",
  unchecked: "Not checked yet",
  usable: "Ready",
  refused: "Refused by OpenRouter",
  no_limit: "Refused by BunnyUI, because it has no spending limit",
  exhausted: "Its spending limit is reached",
  unreachable: "OpenRouter could not be reached",
  unreadable: "Cannot be read",
};

/** What a person can do about a key that does not work. */
const PROBLEMS: Record<string, string> = {
  refused: "OpenRouter refused the key. Save another one.",
  no_limit: "The key has no spending limit. Save one that has a limit.",
  exhausted:
    "The key reached its spending limit. Raise the limit at OpenRouter.",
  unreachable:
    "OpenRouter could not be reached, so the key is not checked. BunnyUI keeps trying.",
  unreadable: "The stored key cannot be read. Save it again.",
};
const REPLACE = new Set(["missing", "refused", "no_limit", "unreadable"]);

export const keyState = (state = "missing") => ({
  stored: state !== "missing",
  /** Nothing works until a person saves a key. */
  needed: REPLACE.has(state),
  label: LABELS[state] ?? sentenceCase(state),
  problem: PROBLEMS[state] ?? "",
});

/** The stored settings as a request, so that one change keeps the others. */
export const providerInput = ({
  revision,
  enabled,
  model,
  budgets,
}: SettingsView["settings"]): ProviderInput => ({
  revision: revision ?? 0,
  enabled: enabled ?? false,
  model: model ?? "",
  run_limit: budgets?.run ?? 0,
  day_limit: budgets?.day ?? 0,
  month_limit: budgets?.month ?? 0,
});
