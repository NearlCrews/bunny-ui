import { longAgo } from "../../shared/age";
import { permissionLabels } from "../../shared/permissions";
import type {
  RuleAction,
  RuleCheck,
  RuleDefinition,
  RuleSummary,
  RuleTrigger,
  RunPage,
} from "../../shared/rules-api";
import { duration } from "./draft";
import { issueLabels, label, outcomeLabels, triggerLabels } from "./labels";

export function problem(check: RuleCheck): string {
  const issue = check.issues[0];
  if (issue) return label(issueLabels, issue.code);
  const missing = check.missing_permissions[0];
  return missing
    ? `Your account needs permission to ${label(permissionLabels, missing)}.`
    : "";
}

function when(trigger: RuleTrigger): string {
  switch (trigger.kind) {
    case "freshness":
      return trigger.change === "returned"
        ? `When a radio is heard again after ${duration(trigger.after_seconds)}`
        : `When a radio goes quiet for ${duration(trigger.after_seconds)}`;
    case "source_health":
      return trigger.change === "stopped"
        ? `When a connection stops for ${duration(trigger.for_seconds)}`
        : "When a connection recovers";
    case "interval":
      return `Every ${duration(trigger.every_seconds)}`;
    case "clock":
      return `At ${trigger.at} (${trigger.timezone}) on the selected days`;
    default:
      return `When ${label(triggerLabels, trigger.kind ?? "message").toLowerCase()}`;
  }
}

function then(action: RuleAction): string {
  switch (action.kind) {
    case "request": {
      const who = {
        trigger_node: "it",
        watched: "watched radios",
        nodes: "selected radios",
        heard: "recently heard radios",
      };
      const what: Record<string, string> = {
        traceroute: "a traceroute",
        request_node_info: "radio details",
        request_telemetry: "readings",
        request_position: "a position",
        request_neighbor_info: "neighbors",
      };
      return `ask ${who[action.target.select]} for ${what[action.operation] ?? "information"}`;
    }
    case "watch":
      return action.watched ? "watch the radio" : "stop watching the radio";
    case "tapback":
      return "react with an emoji";
    case "reply":
      return "reply in the channel";
    default:
      return "show a notice";
  }
}

export function description({
  trigger,
  conditions,
  actions,
  policy,
}: RuleDefinition): string {
  const count = policy?.max_runs ?? 0;
  const period = policy?.max_runs_window_seconds === 3600 ? "an hour" : "a day";
  const limit = count
    ? ` At most ${count} ${count === 1 ? "time" : "times"} in ${period}.`
    : "";
  const test =
    conditions && (conditions.kind !== "group" || conditions.items.length)
      ? " and the conditions match"
      : "";
  const tasks = actions.map(then);
  const last = tasks.pop();
  if (!last) return "Choose what this rule should do.";
  const earlier = tasks.length
    ? tasks.join(", ") + (tasks.length > 1 ? ", and " : " and ")
    : "";
  return `${when(trigger)}${test}, ${earlier}${last}.${limit}`;
}

export function lastRun(rule: RuleSummary, now: string): string {
  const run = rule.last_run;
  if (!run) return rule.unmatched ? "Did not match" : "Has not run yet";
  const result =
    run.outcome === "acted" && run.operation
      ? run.target_name
        ? `Sent to ${run.target_name}`
        : "Sent"
      : label(outcomeLabels, run.outcome);
  return `${result}, ${longAgo(run.started_at, now).toLowerCase()}`;
}

export function usage(policy: RuleDefinition["policy"], used: number): string {
  if (!policy?.max_runs) return "No limit";
  return `${used} of ${policy.max_runs} in ${policy.max_runs_window_seconds === 3600 ? "1 hour" : "24 hours"}`;
}

export function totals(page: RunPage, sends: boolean): string {
  const least = page.counts_incomplete ? "at least " : "";
  return `${least}${page.acted_24h} ${sends ? "sent" : "acted"}, ${least}${page.skipped_24h} skipped`;
}
