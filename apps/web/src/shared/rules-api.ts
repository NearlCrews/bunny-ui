import type {
  AlertInput,
  Alerts,
  Attention,
  AutomationSettings,
  AutomationSettingsInput,
  PreviewSampleInput,
  RuleCatalog,
  RuleCheck,
  RuleDefinitionOutput,
  RuleDetail,
  RulePreview,
  RuleSummary,
  RuleVersion,
  RunPage,
} from "../../../../contracts/foundation-client/types.gen";
import { request, write } from "./api";

export type {
  ActionOutput as RuleAction,
  Alert,
  AlertInput,
  Alerts,
  Attention,
  AttentionItem,
  AutomationSettings,
  CompareOutput as Comparison,
  ConditionOutput as RuleCondition,
  GroupOutput as ConditionGroup,
  PlannedAction,
  PreviewSampleInput,
  PreviewStep,
  RuleAttempt,
  RuleCatalog,
  RuleCheck,
  RuleDetail,
  RuleIssue,
  RulePreview,
  RuleRun,
  RuleSummary,
  RuleTemplate,
  RuleVersion,
  RunPage,
  TargetOutput as RuleTarget,
  TriggerOutput as RuleTrigger,
} from "../../../../contracts/foundation-client/types.gen";

/** The service always returns a complete definition, with every default filled in. */
export type RuleDefinition = RuleDefinitionOutput;

const rulePath = (id: string): string => `/rules/${encodeURIComponent(id)}`;

export type RunFilter = "all" | "acted" | "skipped";
export type RuleChange = "enable" | "disable" | "pause" | "resume";

export const rulesApi = {
  list: (signal?: AbortSignal) => request<RuleSummary[]>("/rules", { signal }),
  catalog: (signal?: AbortSignal) =>
    request<RuleCatalog>("/rules/catalog", { signal }),
  detail: (id: string, signal?: AbortSignal) =>
    request<RuleDetail>(rulePath(id), { signal }),
  version: (id: string, version: number, signal?: AbortSignal) =>
    request<RuleVersion>(`${rulePath(id)}/versions/${version}`, { signal }),
  runs: (
    id: string,
    after?: string,
    signal?: AbortSignal,
    outcome: RunFilter = "all",
    limit = 20,
  ) =>
    request<RunPage>(
      `${rulePath(id)}/runs?${new URLSearchParams({ limit: String(limit), outcome, ...(after ? { after } : {}) })}`,
      { signal },
    ),
  create: (
    definition: RuleDefinition,
    origin: "custom" | "template",
    key: string,
  ) =>
    request<RuleDetail>("/rules", write("POST", { definition, origin }, key)),
  save: (
    id: string,
    definition: RuleDefinition,
    revision: number,
    key: string,
  ) =>
    request<RuleDetail>(
      rulePath(id),
      write("PUT", { definition, revision }, key),
    ),
  remove: (id: string, revision: number, key: string) =>
    request<void>(
      `${rulePath(id)}?revision=${revision}`,
      write("DELETE", undefined, key),
    ),
  change: (id: string, change: RuleChange, revision: number, key: string) =>
    request<RuleDetail>(
      `${rulePath(id)}/${change}`,
      write("POST", { revision }, key),
    ),
  validate: (definition: RuleDefinition, signal?: AbortSignal) =>
    request<RuleCheck>(
      "/rules/validate",
      write("POST", { definition }, undefined, signal),
    ),
  preview: (
    definition: RuleDefinition,
    ruleId: string | null,
    samples: PreviewSampleInput[],
    signal?: AbortSignal,
  ) =>
    request<RulePreview>(
      "/rules/preview",
      write(
        "POST",
        { definition, rule_id: ruleId, samples },
        undefined,
        signal,
      ),
    ),
  settings: (signal?: AbortSignal) =>
    request<AutomationSettings>("/rules/settings", { signal }),
  saveSettings: (body: AutomationSettingsInput, key: string) =>
    request<AutomationSettings>("/rules/settings", write("PUT", body, key)),
  alerts: (signal?: AbortSignal) => request<Alerts>("/alerts", { signal }),
  addAlert: (body: AlertInput, key: string) =>
    request<Alerts>("/alerts", write("POST", body, key)),
  answerOffer: (accept: boolean, key: string) =>
    request<Alerts>("/alerts/offer", write("POST", { accept }, key)),
  attention: (signal?: AbortSignal) =>
    request<Attention>("/attention", { signal }),
  acknowledge: (id: string, key: string) =>
    request<Attention>(
      `/attention/${encodeURIComponent(id)}/acknowledge`,
      write("POST", undefined, key),
    ),
};
