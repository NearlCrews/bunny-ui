# Automation rules and attention

The [compiled reference](../2026-12-24-rules/README.md) shows the earlier M4b
interface. These pages describe the rule design of December 28, 2026. The
[service guide](../../../backend/RULES.md) documents the API and limits.

## Finding a rule

The list at `/rules` gives each rule one sentence, a link, and a switch. Shared
airtime and pause controls stay in Advanced. All rule pages use the wide panel.
The [overview first principle](../system/principles.md#1-simple-first) determines
where each task starts.

| Address | What the person can do | Back |
| --- | --- | --- |
| `/rules/new` | Choose a starting point, start from scratch, or continue an unsaved rule | Rules |
| `/rules/new/edit` | Name the new rule and save it with the switch off | Choose a starting point |
| `/rules/{id}` | Check what runs, the last result, and how much of the limit is used | Rules |
| `/rules/{id}/activity` | Find what happened and why | Named rule |
| `/rules/{id}/edit` | Change the event, conditions, actions, and limits | Named rule |
| `/rules/{id}/preview` | Test the draft without sending or saving | Named rule |
| `/rules/{id}/edit/json` or `/rules/new/edit/json` | Check a definition and apply it to the form | Editor |

## Overview and switch

The overview describes the running version when On and the saved draft when Off.
A paused rule reads Off. A missing field or permission replaces activation with the
first problem and an edit link. On a running rule, `Saved changes not running`
explains that the earlier version continues. The person can still turn it off.
`Run saved changes` starts the same checks as turning on. A pause of all rules,
sending, or the clock remains visible above the switch.

The switch checks the saved revision again. Unsaved edits take the person back
to the form. Before a draft can transmit, the question describes who can hear
it, the upper bound on sends, and the share of the daily airtime limit. Cancel
has focus first. A notice alone needs no question. Turning off cancels waiting
requests. Deleting a rule requires confirmation and removes its versions and
activity in the same transaction. A dispatched request stays in the request list.
See [Protect people and radios](../system/principles.md#11-protect-people-and-radios).

## Editor and drafts

`When`, `If`, and `Then` form one column. A single event choice distinguishes
going quiet from being heard again, and a stopped connection from a recovery.
An empty condition list offers only `Add a condition`. The run limit follows
the actions. The number and its unit share a row where space permits. Each has
its own accessible name. The number disappears for `No limit`.

A blank mesh group takes the only eligible group or the only eligible group
with an enabled direct radio. With one selected group and no alternative, the
selector disappears. Existing selections survive edits. See [Defaults that
work](../system/principles.md#3-defaults-that-work).

Advanced holds waiting times, applicable radio options, and the JSON link.
An unusual value or a field error keeps its control available. Priority stays
in JSON. The hop choice gives the radio setting when the eligible radios agree.
Applying JSON changes the form. Leaving unapplied text asks for confirmation.

The form keeps edits across pages and a renewed sign-in. Signing out or changing
accounts clears drafts. A change of state alone takes the new revision. A
different draft saved elsewhere keeps local edits and blocks saving until the
person resolves the conflict. The person can copy the JSON before discarding.

## Preview and activity

Preview uses the current draft, offers radios and connections in its mesh group,
and checks the draft before each dry run. A scheduled rule shows five upcoming
times. A problem links back to editing.

Activity shows the last 24 hours and the separate unmatched event count.
`Sent` selects runs with an action for a transmitting rule. A rule that sends
nothing uses `Acted`. An action can enter the queue before the radio responds.
Read the outcome on the second line for evidence of a reply. Skipped runs give
the reason. When a radio was asked too recently, the details give the next
possible time if the service knows it.

Consecutive equal results share a row. A change of version, target, action,
result, or reason starts another. The period covers the group and the details
describe its latest run. Stored hourly summaries stand alone. Their known
outcomes count separately. Incomplete totals say `at least`. The version button
shows the enabled time and definition. Command identifiers stay out of the
page. See [Say only what is known](../system/principles.md#7-say-only-what-is-known).

## Alerts

`Settings > Alerts` holds what needs a look, and below it one switch for each alert.
An alert is a rule that only shows a notice, so this page and the editor show the
same rules. Each entry names the radio or the connection, says when it happened, and
leads to it. An entry of a rule can also be dismissed. An account that cannot manage
rules gets no switches and no link to a rule.

A switch follows the service. It moves after the change is saved, keeps its focus,
and stays as it was when the change fails. The page reads its switches again after
each live update, so it shows a change from another session.

`Make your own` asks which radio and what happens. The list of events depends on the
radio, because only an unknown radio can be heard for the first time. After an
upgrade, the page offers the three default alerts once, with `Turn them on` and
`Not now`. The [service guide](../../../backend/RULES.md#alerts) describes how they
are stored.

## Reuse and budgets

The feature uses the shared buttons, fields, notices, confirmation dialog, and
status labels. `RuleField` owns the label, hint, error, and description of every
field, and the shared form context supplies problems by path. The rule screens,
the alerts, and the component catalog load on demand. The catalog shows the
production outcome component for a dry run, a reply, a channel message, a limit, and
a missed time.

## Screen checks

Use [the screen check](../system/principles.md#screen-check) on each
address above. A new page focuses its heading. Back returns to the row that
opened it, reopening Advanced for JSON. The switch and activity filters keep
focus. Removal moves focus to the next entry, the previous entry, or the add
button. A valid save returns to the overview and announces the result. An
incomplete save opens the relevant fields and focuses the first correction.
A confirmed deletion announces the result at the list heading.

The browser cases in `tests/foundation/rules.spec.ts` cover the four overview
states, paused rules, keyboard navigation, a failed read, expired access,
conflicts, both themes, reduced motion, 320 pixels, and double text size.
Check the labels and the number of controls with Advanced closed. A number
with its unit counts once. Activity rows grow with use. The starting list shows the
names of all ten catalog entries and `Start from scratch`. A name says what the
rule does, so no summary follows it, and the page stays within 70 words. The returned-radio traceroute with one radio
has five settings and a JSON link in Advanced. Check the schedule and notice
against the running fixture in `tests/foundation/timed-rules.spec.ts`.
