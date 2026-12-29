import { shortTime } from "../../shared/format";
import type { RuleSummary } from "../../shared/rules-api";

export type Labels = Readonly<Record<string, string>>;

const spaced = (code: string): string => {
  const text = code.replaceAll("_", " ");
  return text.charAt(0).toUpperCase() + text.slice(1);
};

/** An unknown code stays readable, so a newer service never shows an empty label. */
export const label = (labels: Labels, code: string): string =>
  labels[code] ?? spaced(code);

export const triggerLabels: Labels = {
  message: "A channel message is received",
  interval: "On a regular interval",
  clock: "At a time of day",
  node_first_heard: "A radio is heard for the first time",
  neighbor_first_reported: "A radio reports a new neighbor",
  freshness: "A radio goes quiet",
  threshold: "A measurement crosses a limit",
  source_health: "A connection stops",
  command_outcome: "A request of yours to a radio ends",
};

export const fieldLabels: Labels = {
  message_text: "Message text",
  node: "Radio",
  node_own: "Radio is my own",
  node_watched: "Radio is watched",
  hops_away: "Hops away",
  snr_db: "Signal above the noise, SNR (dB)",
  rssi_dbm: "Signal strength, RSSI (dBm)",
  via_mqtt: "Message came over MQTT",
  last_heard_seconds: "Time since last heard",
  metric: "Measurement",
  local_time: "Local time",
};

export const operatorLabels: Labels = {
  matches: "matches pattern",
  is_one_of: "is one of",
  is: "is",
  less_than: "is less than",
  at_most: "is at most",
  greater_than: "is greater than",
  at_least: "is at least",
  between: "is between",
};

export const actionLabels: Labels = {
  tapback: "React with an emoji",
  reply: "Answer in the channel",
  request: "Ask a radio for something",
  notify: "Show a notice",
  watch: "Watch the radio, or stop watching",
};

export const targetLabels: Labels = {
  trigger_node: "The radio that caused the event",
  watched: "Watched radios, in turn",
  heard: "Recently heard radios, in turn",
  nodes: "Selected radios, in turn",
};

export const outcomeLabels: Labels = {
  acted: "Acted",
  skipped: "Skipped",
  no_match: "No match",
  ignored: "Ignored",
  failed: "Failed",
  summary: "Combined runs",
};

/** A preview says what a rule would do, because none of it happened. */
export const previewLabels: Labels = {
  ...outcomeLabels,
  acted: "Would act",
  skipped: "Would skip",
};

export const severityLabels: Labels = {
  info: "Information",
  warning: "Warning",
  critical: "Critical",
};

/** Why something did not happen, for every reason that a run, action, or sample can have. */
export const reasonLabels: Labels = {
  no_match: "The conditions did not match.",
  condition_unknown:
    "A condition needs a value that is unknown, so it did not match.",
  cooldown: "The cooldown is still active.",
  rule_rate_limit: "This rule reached its limit.",
  skipped_offline:
    "This time passed while BunnyUI was not running. The rule does not catch up.",
  stale_event: "The event was too old to act on.",
  automation_paused: "Automation is paused.",
  transmissions_paused: "Sending is paused in BunnyUI.",
  fixture_source_active:
    "A demonstration connection is active, so nothing is sent.",
  automation_loop: "The event came from an automation, so it was not answered.",
  mqtt_only_input:
    "The message arrived only over MQTT, and this rule does not accept that.",
  no_radio_heard_message: "No connected radio heard this message.",
  no_eligible_source: "No connected radio can send this now.",
  no_eligible_target: "No radio can receive this request now.",
  target_unknown: "BunnyUI does not know this radio.",
  target_not_heard_recently: "The radio was not heard recently enough.",
  target_identity_conflict:
    "The radio showed two different public keys. Choose the right one first.",
  target_is_radio: "The sending radio cannot ask itself.",
  meshcore_operation_unproven: "Rules cannot send to MeshCore radios yet.",
  radio_channel_disabled: "The channel is not enabled on the radio.",
  hop_limit_above_configured:
    "The hop limit is higher than the radio is configured for.",
  configured_hop_limit_unknown:
    "BunnyUI has not read the hop limit of the radio yet.",
  channel_utilization_high: "The channel is busy.",
  duty_cycle_hold: "The radio is close to its duty cycle limit.",
  automation_queue_full: "Too many automated requests are waiting.",
  source_interval: "The sending radio sent something too recently.",
  target_interval: "The radio was asked too recently.",
  source_airtime_budget: "The airtime limit of the sending radio is reached.",
  network_airtime_budget: "The airtime limit of the mesh group is reached.",
  retained_input: "A broker stored this message earlier. Rules use live input.",
  cached_input: "This came from the memory of a radio. Rules use live input.",
  delayed_input: "This arrived late from a queue. Rules use live input.",
  imported_input: "This record was imported. Rules use live input.",
  input_not_live: "This record is not live input.",
  replay_suppressed: "This may be a replay of an earlier packet.",
  not_traffic: "This record is not mesh traffic.",
  own_message: "One of your radios sent this message.",
  tapback_input: "Tapbacks never start a rule.",
  direct_message_input: "Direct messages never start a rule.",
  duplicate_input: "The same packet was already evaluated.",
  outside_rule_scope: "The event is outside the scope of this rule.",
  no_command_radio_selected:
    "The radio reaches you only over MQTT, and BunnyUI is not allowed to ask over MQTT yet.",
  run_history_limit:
    "Runs that sent nothing are combined to keep the history short.",
  rule_evaluation_failed: "The rule could not be evaluated. Nothing was sent.",
  stored_rule_invalid: "The stored rule can no longer be read. Save it again.",
};

/** What to correct in a definition, for every issue that a check can report. */
export const issueLabels: Labels = {
  rule_name_required: "Enter a name of 1 to 80 characters.",
  network_required: "Select a mesh group.",
  network_unavailable: "This mesh group no longer exists. Select another one.",
  invalid_source_id: "Select each connection once.",
  source_unavailable:
    "A selected connection does not belong to this mesh group.",
  direct_radio_required:
    "Select at least one connected radio. MQTT connections do not supply readable messages.",
  meshcore_trigger_unsupported: "This event is not available for MeshCore yet.",
  meshcore_operation_unproven: "Rules cannot send on MeshCore radios yet.",
  invalid_interval: "Use an interval from 1 minute to 30 days.",
  invalid_local_time: "Enter a time as HH:MM.",
  unknown_time_zone: "Pick a time zone from the list.",
  day_required: "Select at least one day.",
  invalid_day: "Select each day once.",
  channel_required: "Select at least one channel.",
  invalid_channel_index: "Use a channel from 0 to 7.",
  invalid_freshness_period: "Use a time from 15 minutes to 30 days.",
  unknown_metric: "Select a measurement.",
  invalid_threshold: "Enter a number.",
  clear_value_required:
    "The reset value must be on the other side of the limit, so that noise cannot start the rule again.",
  invalid_health_period: "Use a time from 90 seconds to 24 hours.",
  invalid_command_outcome: "Select at least one result.",
  unsupported_operation: "Select a supported request.",
  node_required: "Add at least one radio.",
  invalid_node_id: "Add each radio once.",
  node_unavailable:
    "BunnyUI does not know a selected radio in this mesh group.",
  invalid_operator: "Select a comparison that this field supports.",
  field_needs_message: "This field is available only for channel messages.",
  field_needs_node: "This field needs an event that is about a radio.",
  pattern_required: "Enter a pattern.",
  pattern_too_long: "Use a shorter pattern.",
  unsupported_pattern:
    "This pattern is not valid. Lookarounds and backreferences are not supported.",
  pattern_too_complex: "Use a simpler pattern.",
  value_required: "Enter a value.",
  empty_time_range: "The start and the end must differ.",
  measurement_age_required: "Use an age from 1 minute to 30 days.",
  invalid_hop_limit: "Use a hop limit from 0 to 7.",
  trigger_has_no_node: "This event is not about one radio.",
  nodes_not_used:
    "Remove the selected radios, or choose Selected radios as the target.",
  invalid_heard_period: "Use a time from 1 minute to 30 days.",
  action_needs_message: "Only a channel message can be answered.",
  invalid_tapback: "Use one emoji.",
  reply_required: "Enter the reply.",
  invalid_reply: "Use a shorter reply without hidden characters.",
  notification_title_required: "Enter the text of the notice.",
  invalid_cooldown_seconds: "Use a cooldown of up to 7 days.",
  invalid_max_responders: "Use 1 to 4 radios.",
  invalid_max_targets: "Use 1 to 10 radios.",
  invalid_max_attempts: "Use 1 to 3 attempts.",
  invalid_max_runs: "Use 1 to 100 runs, or choose No limit.",
  invalid_max_runs_window_seconds: "Choose an hour, a day, or No limit.",
  invalid_retry_delay_seconds: "Use a delay from 5 minutes to 24 hours.",
  invalid_priority: "Use a priority from 0 to 9.",
  message_cooldown_required:
    "A rule that answers messages needs a cooldown of at least 30 seconds.",
  retry_needs_request: "Only diagnostic requests can be tried again.",
  empty_condition_group: "Add a condition to this group, or remove it.",
  action_required: "Add at least one action.",
  one_message_action: "Use one tapback or one reply, not both.",
};

const ranLabels: Labels = {
  failed: "Failed",
  skipped: "Skipped",
  no_match: "Did not match",
  ignored: "Ignored",
};

/** What a rule did last, and what it does next, in one line of the list. */
export function ruleSentence(
  rule: RuleSummary,
  now: Date,
  edited = false,
): string {
  const { last_run: run, next_run_at: next } = rule;
  const reason =
    run?.reason && run.outcome !== "acted"
      ? label(reasonLabels, run.reason)
      : "";
  return [
    edited
      ? "Has changes that are not saved."
      : rule.status === "enabled" && rule.draft_changed
        ? "Runs without the latest changes."
        : "",
    run
      ? `${ranLabels[run.outcome] ?? "Last ran"} ${shortTime(run.started_at, now, true)}. ${reason}`
      : rule.unmatched
        ? "Found no match yet."
        : "Has not run yet.",
    rule.status === "enabled" && next
      ? `Runs next ${shortTime(next, now, true)}.`
      : "",
    rule.transmits ? "Sends on the mesh." : "",
  ]
    .filter(Boolean)
    .map((part) => part.trim())
    .join(" ");
}
