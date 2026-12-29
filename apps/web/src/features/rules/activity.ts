import { longAgo } from "../../shared/age";
import { type ChannelNames, channelLabel } from "../../shared/channel-names";
import { operationLabel, outcomeLabel } from "../../shared/command-labels";
import { dateTime } from "../../shared/format";
import type { RuleRun, RunFilter } from "../../shared/rules-api";
import type { FactRow } from "../../ui/fact-row";
import { airtime } from "./draft";
import {
  actionLabels,
  fieldLabels,
  label,
  outcomeLabels,
  reasonLabels,
} from "./labels";

export interface RunGroup {
  first: RuleRun;
  last: RuleRun;
  count: number;
  key: string;
}

/** For the middle of a line. A name such as BunnyUI or MQTT keeps its letters. */
const inLine = (text: string): string =>
  text.replace(/^[A-Z][a-z]*\b/, (word) => word.toLowerCase());

function describe(run: RuleRun) {
  const attempt =
    run.attempts.find((item) => item.decision === "send") ??
    run.attempts.find((item) => item.decision === "apply") ??
    run.attempts[0];
  const node = run.facts.node as { name?: string; id?: string } | null;
  const source = run.facts.source as { name?: string; id?: string } | null;
  const target =
    attempt?.target_name ||
    attempt?.target_native_id ||
    node?.name ||
    source?.name ||
    "";
  const reason = run.reason || attempt?.reason;
  const sent = run.outcome === "acted" && attempt?.decision === "send";
  const verb = sent ? "Sent" : label(outcomeLabels, run.outcome);
  const why =
    reason === "target_interval"
      ? "the radio was asked too recently"
      : reason
        ? label(reasonLabels, reason).replace(/\.$/, "")
        : sent && attempt.outcome
          ? attempt.outcome === "completed"
            ? "Replied"
            : outcomeLabel(attempt.outcome, attempt.operation)
          : "";
  return {
    attempt,
    target,
    verb,
    why,
    id: attempt?.target_id ?? node?.id ?? source?.id ?? target,
    reason,
  };
}

export function runGroups(
  runs: readonly RuleRun[],
  filter: RunFilter = "all",
): RunGroup[] {
  const groups: RunGroup[] = [];
  for (const run of runs) {
    const { id, reason } = describe(run);
    const summary = run.outcome === "summary";
    // A stored summary may span different targets and reasons. Never merge it with a neighbor.
    const key = summary
      ? run.id
      : JSON.stringify([
          run.outcome,
          id,
          reason,
          run.version,
          run.attempts.map((a) => [
            a.target_id,
            a.kind,
            a.operation,
            a.outcome,
            a.decision,
            a.reason,
          ]),
        ]);
    const count =
      summary && filter !== "all"
        ? Number(run.facts[filter] ?? 0)
        : run.repeated;
    const previous = groups.at(-1);
    if (previous?.key === key) {
      previous.count += count;
      previous.last = run;
    } else if (count) groups.push({ first: run, last: run, key, count });
  }
  return groups;
}

export function lines(
  { first, last, count }: RunGroup,
  now: string,
  filter: RunFilter,
  mayContinue = false,
) {
  const { verb, target, why, attempt } = describe(first);
  const age = longAgo(first.started_at, now);
  if (first.outcome === "summary") {
    const kind = filter === "all" ? (count === 1 ? "run" : "runs") : filter;
    return [`${count} ${kind}`, `Combined history, ${age.toLowerCase()}`];
  }
  const what =
    verb === "Sent" && attempt?.operation
      ? operationLabel(attempt.operation)
      : verb === "Acted" && attempt
        ? label(actionLabels, attempt.kind)
        : "";
  if (count > 1) {
    const reason = why || what;
    return [
      `${mayContinue ? "At least " : ""}${count} ${verb.toLowerCase()}` +
        (reason ? `: ${inLine(reason)}` : ""),
      [`${age} to ${longAgo(last.started_at, now).toLowerCase()}`, target]
        .filter(Boolean)
        .join(", "),
    ];
  }
  const subject = [what, target].filter(Boolean).join(" to ");
  return [
    verb + (subject ? `: ${subject}` : ""),
    age + (why ? `: ${inLine(why)}` : ""),
  ];
}

export function runFacts(
  { first, last, count }: RunGroup,
  channels: ChannelNames,
): FactRow[] {
  const facts: FactRow[] = [];
  const combined = first.outcome === "summary";
  const end =
    combined && typeof first.facts.last_at === "string"
      ? first.facts.last_at
      : first.started_at;
  facts.push(
    (combined ? first.repeated > 1 && !!first.facts.last_at : count > 1)
      ? {
          name: "Period",
          value: `${dateTime(last.started_at)} to ${dateTime(end)}`,
        }
      : {
          name: combined ? "First run" : "Time",
          value: dateTime(first.started_at),
        },
  );
  if (combined) {
    const { acted = 0, skipped = 0, failed = 0 } = first.facts;
    const known = Number(acted) + Number(skipped) + Number(failed);
    facts.push({
      name: "Outcomes",
      value:
        known === first.repeated
          ? `${acted} acted, ${skipped} skipped, ${failed} failed`
          : "Individual results are unavailable",
    });
  } else {
    const actions = first.attempts;
    const { attempt } = describe(first);
    const others = actions.filter((item) => item !== attempt);
    if (others.length)
      facts.push({
        name: "Other actions",
        value: others
          .map((item) => {
            const action = item.operation
              ? operationLabel(item.operation)
              : label(actionLabels, item.kind);
            const why = item.reason
              ? label(reasonLabels, item.reason)
              : item.outcome
                ? outcomeLabel(item.outcome, item.operation)
                : label(
                    { send: "Sent", apply: "Acted", skip: "Skipped" },
                    item.decision,
                  );
            return [action, item.target_name || item.target_native_id, why]
              .filter(Boolean)
              .join(", ");
          })
          .join("; "),
      });
    const sources = [
      ...new Set(
        actions
          .filter((a) => a.decision === "send")
          .map((a) => a.source_name)
          .filter(Boolean),
      ),
    ];
    if (sources.length)
      facts.push({ name: "Sent by", value: sources.join(", ") });
    const names = [
      ...new Set(
        actions.flatMap((a) =>
          a.channel_index === null
            ? []
            : [channelLabel(a.channel_index, channels)],
        ),
      ),
    ];
    if (names.length) facts.push({ name: "Channel", value: names.join(", ") });
    const cost = actions.reduce((total, item) => total + item.airtime_ms, 0);
    if (cost) facts.push({ name: "Airtime", value: `About ${airtime(cost)}` });
    const next = first.next_at ?? actions.find((a) => a.next_at)?.next_at;
    if (next) facts.push({ name: "Can run again", value: dateTime(next) });
    const conditions = first.facts.conditions as
      | { field: string; result: boolean | null }[]
      | undefined;
    if (conditions?.length)
      facts.push({
        name: "Conditions",
        value: conditions
          .map(
            (c) =>
              label(fieldLabels, c.field) +
              " " +
              (c.result === null
                ? "unknown"
                : c.result
                  ? "matched"
                  : "did not match"),
          )
          .join(", "),
      });
  }
  facts.push({ name: "Rule version", value: String(first.version) });
  return facts;
}
