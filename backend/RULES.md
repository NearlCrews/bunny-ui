# Rules and automation

Status: accepted M4b behavior under owned synthetic fixtures. This guide describes implemented behavior, not a deployed service. The [command architecture](../docs/architecture/radio-commands.md) owns the transmission requirements. The M4b brief records the engineering choices and the acceptance matrix.

A rule watches for one kind of event, checks conditions, and then acts. Templates and custom rules use the same definition, editor, and engine. A rule never opens a radio connection. Everything that it sends is a command in the [shared queue](COMMANDS.md), with the same pacing, ownership, and evidence as a manual request.

## What a rule can do

| Part | Supported values |
| --- | --- |
| Trigger | Regular interval, time of day, channel message, new node, new neighbor, node that goes silent or returns, measurement that crosses a limit, source that stops or recovers, and result of a manual request |
| Condition | A tree of `all`, `any`, and `not` with at most 4 levels and 24 entries. A group, a `not`, and a comparison each count as one level and one entry |
| Action | A diagnostic request, a tapback or fixed reply to the message that started the rule, a notice in the Attention list, and the watched flag of a node. A rule has at most 4 actions |
| Policy | A rolling limit for the whole rule, cooldown for the rule or each node, responding radios, nodes for each run, attempts, priority, and MQTT-only input |

## Alerts

An alert is a rule that only shows a notice. `Settings > Alerts` lists them as switches, and `domain/alerts` builds them. An alert has no engine of its own.

- The first source of a network adds its default alerts, in the transaction that saves the source: battery below 20%, a watched node that is silent for 6 hours, and a source that is down for 10 minutes. A MeshCore network gets only the last one. They start enabled, need no permission to transmit, and appear in the audit log as `alert.default`.
- `rule.alert` marks a default alert. When a person turns one off, `rule_runtime.alerts_off` keeps its kind, and later networks get that kind disabled.
- An upgrade adds them disabled and sets `rule_runtime.alerts_offer`. `POST /api/v1/alerts/offer` answers this offer once. Accepting it enables only the alerts that nobody has turned on, turned off, or changed. Declining it leaves every kind off, also for later networks. While the offer is open, a new network gets its alerts disabled as well.
- `GET /api/v1/alerts` lists them, and `POST /api/v1/alerts` makes one from two choices, once for each network that it concerns. An equal alert is enabled instead of added again: a paused one continues with its active version, and a disabled one needs a valid draft. Both need `rules:manage`. A switch uses the `enable`, `pause`, and `resume` calls of the rule.

## The catalog

`GET /api/v1/rules/catalog` lists the exact fields, limits, templates, and unsupported features. These features stay unsupported:

- Setting the time of a node, managing its keys, or changing its configuration.
- Deleting nodes or history.
- Reading or answering direct messages.
- Sending to MeshCore nodes, or reading MeshCore messages.

## Drafts, versions, and permissions

A draft can be incomplete. `POST /api/v1/rules/{id}/enable` checks it again and stores an immutable version. That version keeps running while a later draft changes, and each run names the version that it used. Every template starts disabled.

| Action | Permission |
| --- | --- |
| Read, edit, preview, pause, disable, or delete a rule | `rules:manage` |
| Enable or resume a rule | `rules:manage`, and the permission for each thing that it does: `radio:command` for a request, `messages:send` for a tapback or reply, `admin` for the watched flag, and `messages:read` for reading message text |
| Raise an airtime budget, resume automation, or accept a changed clock | `rules:manage` and `radio:command` |
| Read the Attention list | `observe:read` |
| Dismiss a notice | `rules:manage` |

Every change needs an `Idempotency-Key`. A change to an existing rule also needs its `revision`. A stale revision is a conflict, so one session cannot overwrite the draft of another. Validation errors name the field that needs a correction.

The rule switch uses `POST /api/v1/rules/{id}/enable` and `POST /api/v1/rules/{id}/disable`. A paused rule appears off. Enabling it checks the saved draft and reuses the latest version when unchanged. The separate `pause` and `resume` operations remain available to API clients.

`DELETE /api/v1/rules/{id}?revision={revision}` accepts a rule in any state. The transaction locks the rule, checks the revision, cancels waiting requests, clears retries, closes notices, and then deletes the rule, its versions, and its activity. A dispatched command cannot be recalled. Request history and airtime already charged survive deletion.

`GET /api/v1/rules/catalog` lists enabled direct Meshtastic radios in `radios`. Each entry gives its source ID, network ID, and the hop limit reported for the current configuration, or null if unknown. This list helps the form choose a mesh group. The command planner still checks the path at execution time.

## Which events count

- Only live input can start a rule. An alert, which only shows a notice, also uses what a connected radio reports about itself. Retained, cached, delayed, imported, and repeated records never do.
- A message counts once, whatever the number of sources that heard it. The engine waits 3 seconds for other receptions and then selects the radio that answers.
- A message needs a direct radio. If every reception came through MQTT, the rule must accept such input explicitly.
- Tapbacks, messages from owned radios, and packets that BunnyUI sent never start a message rule. A request that a rule sent never starts a rule about request results.
- An event older than 2 minutes is recorded and not acted on.
- A rule about silent nodes takes a baseline when it is enabled. Nodes that were already silent are not news. No node becomes silent while no eligible source collects. After such a gap, and after the engine was stopped, the engine corrects the state of each node without an event.
- A rule about a measurement that can do more than show a notice takes the same baseline. An alert reports a value that is already past its limit, also at its first look, after the engine was stopped, and after a backlog, if the value is at most one day old.

## How often a rule acts

`policy.max_runs` is 0 for no limit, or 1 to 100. `policy.max_runs_window_seconds`
is 3,600 for an hour or 86,400 for a day. A rule without these fields has no
limit. The window rolls from the time each run acted. A run counts once if at
least one action took place, including a send that entered the queue. Skips,
unmatched events, previews, and further attempts of the same run use no places.
The count follows the rule across versions, pauses, changes in state, and restarts.
Runs combined into a history summary before a limit was set do not count.
The list and detail give `runs_in_window` for the running version when enabled
and for the saved draft otherwise. This uses the planner's rolling window,
counts every qualifying run even after the limit drops, and returns zero
without a limit. The check's estimate gives `daily_budget_ms` alongside
`airtime_ms`. The daily budget is 24 times the smaller of the hourly network
budget and the combined hourly budgets of eligible radios. Both values are
zero for a rule that sends nothing.

The test reply starts at six in an hour. The returned-radio and new-neighbor
traceroutes start at six in a day, and the new-radio details rule starts at twelve
in a day. Scheduled and notice templates start without a limit.

## Limits on transmissions

These limits apply before a command exists. The pacing of the command queue applies afterward.

| Limit | Value |
| --- | --- |
| Airtime of all rules on one radio | 18 seconds in any hour. The owner can set 1 to 108 seconds |
| Airtime of all rules on one network | 36 seconds in any hour. The owner can set 1 to 216 seconds |
| Traceroute | One for each radio every 3 minutes, checked again before dispatch, and one for each target every 3 hours |
| Neighbor request | One for each target every 4 hours |
| Other diagnostic requests | One for each target every hour |
| Tapback or reply | One for each radio every 2 seconds, and a rule cooldown of at least 30 seconds |
| Channel utilization | Nothing is sent above 25%, or during a duty cycle hold. The value must come from the radio itself, over its own connection. A report that arrives through the mesh is not used. The last value counts for one hour, also after a new connection |
| Waiting commands from rules | 10 for each radio |

Airtime is an estimate from the modem preset, the packet size, and one expected reply. An unknown preset uses the slowest settings. Repeats by other nodes are not counted. A budget cannot be turned off. A sender can forge its identity, so budgets cover the radio and the network, and never only the sender. A radio keeps its used airtime when its source moves to another network.

A manual request goes before a waiting automated request. A request is tried again only after `No response`, at least 5 minutes later, and through every check. The interval at dispatch also counts manual traceroutes of that radio. A tapback or reply is never tried again.

## Schedules, downtime, and the clock

- A scheduled time that is more than 60 seconds late was missed. The engine records one `skipped_offline` run for all missed times and continues with the next future time. It never makes up for them.
- A time of day uses an IANA time zone. A local time that occurs twice runs once. A local time that does not exist runs when the clock changes.
- If the clock of the host moves back by more than 5 seconds, schedules wait and Attention shows it. They continue when the clock passes the last seen time, or when the owner accepts the present time with `accept_clock`.
- A retry that became due more than 60 seconds ago was also missed. The engine records it as `skipped_offline` and does not send it.
- After a restore, waiting signals and retries are dropped, every schedule moves to the future, and transmissions stay paused.

## Message text

This section covers the copy of a text that a rule reads. [Messages](MESSAGES.md) describes the history that people read, which has its own rules. The text of a channel message goes to `rule_message_input` only while an enabled rule on that network reads text and the engine is running. The transaction that evaluates the message deletes it. Maintenance and every health report of a source delete anything older than 10 minutes, so text does not stay when only the worker stops. If every BunnyUI process stops, the next one that starts deletes it. Rules never read direct messages. Run history, events, logs, and exports never contain message text, and neither does this copy enter a backup. Text that a rule sends stays in `radio_command_text` only until the command is dispatched or ends.

Patterns use [RE2 syntax](https://github.com/google/re2/wiki/Syntax), with at most 256 characters. Backreferences and lookahead are errors. A pattern reads at most 240 bytes.

## Preview

`POST /api/v1/rules/preview` evaluates a definition with the planner that the engine uses, and stores and sends nothing. Give it up to 20 sample events. A sample can be a duplicate, retained, cached, or forged message, so a person can see what the rule would ignore. A scheduled rule previews its next five runs. A preview counts its simulated acts and, for a saved rule, acts in the rule's history.

## Run history and Attention

Each run records the trigger, the version, the outcome, and each action with its reason, radio, target, estimated airtime, and command ID. A limit also gives the next time at which the action is possible. An event that does not match increases a counter on the rule. After 60 records in an hour, further runs share one record, except for runs that send or act under a rate limit. Runs stay for 90 days.

The summary's `last_run` includes `target_name` and `operation` when available.
A send takes precedence over a local action or a skipped request. A send
decision means that the request entered the queue. The command outcome
records what happened afterward.

`GET /api/v1/rules/{id}/runs` accepts `outcome=all` (default), `acted`, or
`skipped`. Filtering comes before `limit` and `after`. Pass `next_after` back
as the next cursor. Every page includes `acted_24h`, `skipped_24h`, and
`counts_incomplete` across all results, independent of filter and cursor.
One run counts once even when it has several actions.

A stored `summary` counts `repeated` runs. New summaries keep counts by outcome
and the most recent time in `facts`, separately for each version. In filtered
history use only the matching count. A legacy summary without a breakdown
appears in All. The rolling totals include known counts from whole summaries
inside the window. A partial hour that crosses the cutoff or an unknown split
makes the totals lower bounds. When `counts_incomplete` is true, display
`at least` with each total. No schema change or reconstruction of old outcomes
is required.

`GET /api/v1/attention` combines notices from rules with present problems, such as a stopped source, a failed rule, or an engine that has been silent for 90 seconds. It sends nothing outside BunnyUI.

Each radio with conflicting public keys has its own attention item. The item includes the radio ID and a display name so the interface can open its key review. The response lists up to 50 identity items and includes all conflicts in the total.

A notice about a silent node, a measurement, or a stopped source closes by itself when its cause ends. Every notice of a rule closes when the rule is paused, disabled, or replaced. A stopped source is one entry: while the default connection alert covers it, or a person turned that alert off after it ran, the list has no separate problem for it. While the clock is held, rules that start with a schedule or a silent node do not run, and nothing is tried again. Rules that answer a message still run. So the list names a lost source itself, unless an open notice already does. After 20 open notices of one rule, further nodes share one summary, which closes when all of those nodes recovered. A radio is your own while its connection is switched on. Without it, the radio counts like any other, so an alert covers it when it is watched.

## Engine and failure behavior

The engine runs inside the worker, on the database connection that holds the projector lock. A second worker cannot evaluate a rule. One transaction stores a run with its attempts, cooldown, budget use, and commands, so a crash leaves all of them or none. A rule that fails is recorded and appears in Attention. Other rules continue. If a whole step fails, the engine waits 30 seconds, and projection continues.

| Module | Responsibility |
| --- | --- |
| `domain/rule_definition`, `rule_checks`, `rule_codec` | The definition, its validation, and its JSON form |
| `domain/rule_events`, `rule_conditions`, `rule_schedule`, `rule_limits`, `airtime` | Input, conditions, time, and limits |
| `domain/rule_planning`, `rule_preview` | `plan_run`, which the engine and the preview share |
| `domain/alerts`, `storage/alerts` | The default alerts, and those that a person makes from two choices |
| `domain/rule_catalog`, `rule_templates`, `rule_views` | What clients can show |
| `storage/rule_signals`, `rule_subjects`, `rule_world` | Events from the projector, watched state, and facts for the planner |
| `storage/rule_engine`, `rule_runs`, `rule_maintenance` | One engine step, its records, and cleanup |
| `storage/rules`, `rule_views`, `services/rules`, `api/rules` | The supported API |
| `runtime/rule_worker`, `runtime/text_patterns` | The worker loop and RE2 |

To add a trigger, condition, or action, add it to the definition and its checks, the planner, the catalog, and the label tables of the web application. `labels.test.ts` fails when a reason, issue, trigger, field, or action has no label.

## Tests

The tests in `backend/tests/rules` use fictional radios and an owned PostgreSQL fixture. `bench.py` provides the engine with a controlled clock. `test_rule_input.py` covers duplicate, retained, cached, and forged input. `test_rule_recovery.py` covers downtime, restore, and clock changes. `test_alerts.py` and `test_alert_storage.py` cover the default alerts, their choices, and the upgrade. `tests/foundation/rules.spec.ts` and `alerts.spec.ts` cover the interface. No test needs a radio or a broker.
