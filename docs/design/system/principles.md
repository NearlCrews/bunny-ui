# Design principles

Status: approved by the owner on December 26, 2026. These principles apply to every screen, message, alert, setup, and plugin in BunnyUI, and to every change to them.

BunnyUI is for a person who has a radio and wants to know what their mesh is doing. They may have started today. Experts are welcome, and everything they need stays available, one step further in.

## How to use this document

- **Before you design or change a screen**, read the principles, then fill in the [screen check](#screen-check).
- **This document decides.** If another document, mockup, or existing screen disagrees with it, this one wins, and the other one is corrected in the same change.
- **Every rule has a basis.** `Standard` means a requirement, `Evidence` means research or a tested design system, `Guidance` means the advice of a vendor or a comparable product, `Owner` means a decision of the project's owner, and `Project` means our own judgment, which a test with people can overturn. The IDs in brackets lead to the [sources](sources.md).
- **When two principles conflict**, use this order: safety and truth, then access for everyone, then simplicity, then consistency, then appearance.

| | Principle | In one line |
| --- | --- | --- |
| 1 | [Simple first](#1-simple-first) | Show what most people need, and keep the rest one step away. |
| 2 | [Guide every setup](#2-guide-every-setup) | One question at a time, with the answer already filled in. |
| 3 | [Defaults that work](#3-defaults-that-work) | A person who changes nothing gets a good result. |
| 4 | [Plain words](#4-plain-words) | Say it as you would to a neighbor. |
| 5 | [One home for each thing](#5-one-home-for-each-thing) | Four places, always in the same order. |
| 6 | [A map that explains itself](#6-a-map-that-explains-itself) | Names and sentences first. A legend only on request. |
| 7 | [Say only what is known](#7-say-only-what-is-known) | Never sound more certain than the evidence. |
| 8 | [One meaning for each color](#8-one-meaning-for-each-color) | And never color alone. |
| 9 | [Always show where things stand](#9-always-show-where-things-stand) | Working, waiting, empty, or failed, with a way forward. |
| 10 | [Interrupt rarely](#10-interrupt-rarely) | An alert means that there is something to do. |
| 11 | [Protect people and radios](#11-protect-people-and-radios) | Private, reversible, and quiet on the air by default. |
| 12 | [Works for everyone, on every screen](#12-works-for-everyone-on-every-screen) | Touch, keyboard, screen reader, large text, and phone. |
| 13 | [AI helps and never decides](#13-ai-helps-and-never-decides) | Labeled, checkable, and optional. |
| 14 | [One system](#14-one-system) | The same thing looks and works the same everywhere. |

## 1. Simple first

A screen answers one question. It shows what most people need to answer it, and nothing else.

- Put details in **one collapsed section, at the end of the screen**, whose label says what is inside, such as `Advanced radio details`. `Evidence` [NN-DISCLOSE](sources.md#nn-disclose) `Owner`
- Never put an advanced section inside another one. Two levels is the limit. `Evidence` [NN-DISCLOSE](sources.md#nn-disclose) One exception: each fact behind an answer in Ask can open its exact values. `Owner`
- Never hide something that most people need. Some people do not open collapsed sections. `Evidence` [GOV-DETAILS](sources.md#gov-details)
- If something inside a collapsed section is wrong or needs attention, say so outside it. `Project`
- Before you add an element, name the one that it makes less visible. Every extra piece competes with the others. `Evidence` [NN-MINIMAL](sources.md#nn-minimal)
- Give the overview first, then let people narrow it, then show the details of one thing. `Guidance` [SHNEIDERMAN](sources.md#shneiderman)
- Show one main action. Everything else looks quieter. `Project`

**Check:** a main screen, with its advanced section closed, has at most 70 words and 12 controls. Names and messages that people wrote do not count. `Project`: the owner rejected screens of 195 to 248 words with 25 to 28 controls. The screens of the chosen design have 11 to 58 words and 1 to 10 controls.

## 2. Guide every setup

Setting something up is a short conversation, never a page of options. This covers radios, phone apps, alerts, channels, network names, AI, and every plugin.

- Ask **one question on each step**, and only what BunnyUI needs. `Evidence` [GOV-QUESTION](sources.md#gov-question) [NN-WIZARD](sources.md#nn-wizard) `Owner`
- **Look before you ask.** If BunnyUI can find a radio, a port, or an address, it shows what it found and asks whether it is right. `Guidance` [HA-DISCOVER](sources.md#ha-discover) [A-SETTINGS](sources.md#a-settings)
- The person always confirms which radio it is. Finding a radio is not permission to use it. For a new radio on a USB cable, `Connect` beside its name is the confirmation. `Project`
- Name the button for what happens next, such as `Connect Harbor Light`, not `Next`. `Guidance` [A-WRITING](sources.md#a-writing)
- **Test the connection before saving.** If it fails, return to the same step with what was entered, and say what to do. `Guidance` [HA-TEST](sources.md#ha-test) `Evidence` [NN-ERROR](sources.md#nn-error)
- Let people go back, leave, and continue later. Never ask for the same thing twice. `Evidence` [NN-WIZARD](sources.md#nn-wizard) `Standard` [W-REDUNDANT](sources.md#w-redundant) `Guidance` [HA-ONBOARD](sources.md#ha-onboard)
- With more than three steps, end with a summary in which each answer can be changed. `Evidence` [GOV-CHECK](sources.md#gov-check)
- Leave everything that is not needed for a first result until later. `Guidance` [A-ONBOARD](sources.md#a-onboard)
- Finish by showing the result, such as `Harbor Light is connected. It already hears 7 radios.` `Project`

**Check:** each step has at most 50 words, 5 controls, and one question. A person with a radio on USB reaches the map in three choices. Everything can be set up in the interface, with no file to edit. `Guidance` [HA-FLOW](sources.md#ha-flow) `Project`

## 3. Defaults that work

Most people keep the settings that they are given, so a default is a decision that we make for them. `Evidence` [NN-DEFAULTS](sources.md#nn-defaults) [JACHIMOWICZ](sources.md#jachimowicz)

- Choose the value that suits most people, or the safest one when it affects privacy or the air. `Guidance` [A-SETTINGS](sources.md#a-settings) [GDPR](sources.md#gdpr)
- Before you add a setting, try to choose the answer. A setting that nearly everyone leaves alone does not belong on a first screen. `Guidance` [A-SETTINGS](sources.md#a-settings)
- Fill in every advanced field with the value that BunnyUI uses. An empty field that only an expert can fill is a defect. `Project`
- Say what the default is, next to the control. `Project`
- Every new setting is added to this table, with its reason.

| Setting | Default | Reason |
| --- | --- | --- |
| Map | On, with streets and place names | A person recognizes where they are. `Owner` |
| First view of the map | The person's own radios and the radios around them | It shows their mesh, not the world. |
| Time | Now, with the last 24 hours | The question is nearly always about now. |
| Lines on the map and in the graph | All of them for up to 25 lines on the map and 500 in the graph. Above that, only those of the person's own radios and of the opened one, and reports that the person asked for. `All known connections` in the legend changes it, the browser remembers the choice, and `Reset` returns to this | A few lines explain, and hundreds hide the map. |
| Traffic line types | Radio and MQTT | The first view includes both kinds of known paths. The legend lets each person hide either kind. |
| Alerts | On for a low battery, a radio that goes quiet, and a lost connection, and only for the person's own radio and the radios that they watch | Useful from the start, and quiet in a large mesh. |
| Theme | The one that the device uses, light or dark | There is nothing to ask, and either theme is one press away. `Owner` |
| Groups on the map | Radios within 48 pixels of each other. The control shows this as a distance, and it follows the scale of the map | A few clear groups at every zoom. The person can change it on the map. `Owner` |
| Packets on the map | Off. One map button turns them on, and the browser remembers it | A map that moves by itself distracts, and a phone needs its battery. `Owner` |
| Looking for radios | Names of USB ports and one question to the local network when the page opens. Bluetooth only after the person picks it. Nothing is opened before the person picks a radio | Most people then see their radio without a choice. The question contacts no radio, and Bluetooth needs more rights on the computer. `Owner` |
| A radio that a person adds | It collects at once, joins the only mesh or a new one named `My mesh`, and never transmits by itself | The person has just confirmed which radio it is. |
| A mesh over MQTT | The public server of the Meshtastic project, the channel `LongFast`, and the region that fits the time zone of the browser | It works without an account, and one field changes it. |
| A new connection for the phone app | The first radio, the name `<radio> at home`, the first free port, the local network open, and apps may send. The page says who can connect before anything opens | A phone at home works with one button. The review names every place that can connect. |
| Which radio sends a message | The first one that can send | Most people have one radio, and the field appears only with several. |
| What a question is about | Every radio, or what the map shows after `Ask AI about this` | Nobody gets half an answer because of a filter that they forgot. |
| Units | Those of the region of the browser's language. `Appearance` in Settings has the [choice](foundations.md#units) | Most people get theirs without a question, and a language does not always tell the region. `Owner` |
| Clock and time zone | Those of the browser | There is nothing to ask. |
| Sending on the radio | Only when the person sends something | BunnyUI does not use the air on its own. |
| How often a rule acts | Six times in an hour for `Something else` and the test reply. Six times in a day for event traceroutes, and twelve for new-radio details. Scheduled and notice templates have no limit | Limits reduce repeated work and keep new event rules quiet on the air. Saved rules keep their settings. `Owner` |
| AI | Off until a provider is added | It costs money and sends facts to another company. |
| Sharing outside this computer | Off | Private until someone chooses otherwise. |
| Keeping message text | The [current storage rules](../features/messages.md) | This principle does not change them. |

**Check:** a new person who presses only the main button on each screen ends with a working map, a connected radio, and useful alerts.

## 4. Plain words

- Write for someone who does not know radio terms. Use the [words of this project](foundations.md#words), one word for each thing. `Evidence` [NN-TEN](sources.md#nn-ten)
- Put the technical name and the exact value in the advanced section, where an expert looks for them: `Signal quality (SNR) +6.5 dB`. `Project`
- Cut every word that does no work. Do not explain the interface in the interface: if it needs a paragraph, change the design. `Guidance` [A-WRITING](sources.md#a-writing) [MS-VOICE](sources.md#ms-voice) `Owner`
- Keep one idea in each sentence, at most 25 words. Use sentence case, and "you". `Evidence` [GOV-WORDS](sources.md#gov-words) `Guidance` [MS-VOICE](sources.md#ms-voice)
- Put the button of a form after all of the fields that it saves, including a collapsed advanced section that belongs to the form. The main action comes first, and `Cancel` or `Discard changes` after it. A button that deletes stands apart, below. `Owner`
- A text field stops at its limit. A sentence or a message shows the count below its field, such as `28 of 200 characters`. A field that grows never moves the page. `Owner`
- Start each button with a verb, and keep the same verb through the task: `Add this alert`, then `Alert added`. `Guidance` [A-WRITING](sources.md#a-writing)
- Say what a person would say aloud: "Waiting for a reply", not "Not known yet if it went out". A value is "unknown", never "not known". Write "may" for what is possible, "is not allowed to" for what is forbidden, and "current" instead of "present". `Owner`
- When BunnyUI cannot do something, say what is wrong, and then what the person can do about it: "This radio reaches you only over MQTT, and BunnyUI is not allowed to ask over MQTT yet. To allow it, open the settings of your radio, then Advanced." Do not use "there", "those", or "that one" for something that the sentence did not name. `Owner`
- Label a check box for what happens when it is on, without a "not" or a "without": "Encrypt the connection", not "Allow a connection without encryption". `Owner`
- A number that a person cannot judge gets an example beside it: "About 22 short messages an hour on LongFast". `Owner`
- An icon without words has a tooltip, on hover and on keyboard focus, with the same words as its accessible name. `Owner`
- Name what an account can do, never the code of a permission or the name of an internal part. `Project`
- Write "cannot" and "do not". Leave out "please", "successfully", "oops", and exclamation marks. `Evidence` [GOV-WORDS](sources.md#gov-words) `Project`

**Check:** read the screen aloud to someone who does not own a radio. They can say what it is for.

## 5. One home for each thing

- The main places are **Map, Messages, Ask, and Settings**, always in this order, on every screen size, with a control to hide the panel to a corner `Menu` button and reopen it. `Evidence` [NN-MENU](sources.md#nn-menu) `Standard` [W-NAV](sources.md#w-nav) `Owner`
- Four is the limit. A new feature joins one of them. A fifth place needs the owner's decision. `Evidence` [NN-MENU](sources.md#nn-menu) `Project`
- A radio is the center of its own information. Its battery, messages, alerts, and history start from that radio. `Project`
- Views for experts, such as traffic, links, topology, rules, and storage, open from the advanced section of Settings. They keep their own addresses, so that a bookmark or a link still works. `Project`
- `Back` names the place that it returns to, and the browser's own Back button does the same. `Project`
- Closing a panel, or moving between places, keeps the map where it was and keeps unsent text. `Project`

**Check:** ask someone where they would look for the new thing before you tell them. If they do not find it at the first or second try, move or rename it.

## 6. A map that explains itself

The map is the background of the whole application, and it carries information rather than decoration.

- **No legend covers the map by itself.** Put the explanation on the thing itself: a name on each marker, and a sentence for a line, such as `Harbor Light hears Otter Cove only faintly`. The color of a line says whose it is, so one map button opens a short key with the switches for the lines. It closes again, and nobody needs it to read a line. `Owner` `Guidance` [DW-TEXT](sources.md#dw-text) [DW-KEY](sources.md#dw-key)
- Nothing permanent covers the map except the panel (or its minimized `Menu` button), the map buttons, and the credit for the map data. The note of the [packet view](../features/packet-view.md) may too, while the view is on. `Owner`
- If a mark needs explaining before anyone can use it, choose a different mark. `Project`
- The map underneath stays muted, so that radios and lines stand out. `Guidance` [A-MAPS](sources.md#a-maps)
- Combine markers only where they would overlap, and show how many there are. The person's own radio, the selected radio, the radios that they watch, and those that need a look are never combined. `Guidance` [A-MAPS](sources.md#a-maps) `Project`
- The same radios are always in a list beside the map, with search. Nobody needs the map to find a radio. `Evidence` [NN-MAPS](sources.md#nn-maps) `Standard` [W-TARGET](sources.md#w-target)
- A radio without a position appears in the list, with `No position`. Never invent a place for it. `Project`
- The selected radio stays visible beside the panel. `Guidance` [A-MAPS](sources.md#a-maps)
- Zooming and moving the map also work with buttons, taps, and keys. `Standard` [W-DRAG](sources.md#w-drag)
- The credit for the map data is always visible, and never under the panel. `Standard` [OSM-CREDIT](sources.md#osm-credit)
- If the map cannot load, the radios, lines, and list keep working. `Guidance` [OFM](sources.md#ofm)
- In a chart, use bars or lines, put the units on the chart, and give a number something to compare it with. `Evidence` [NN-CHARTS](sources.md#nn-charts)

**Check:** cover everything except the map. A new person can say which radio is theirs, which one needs a look, and what a line means after tapping it.

## 7. Say only what is known

BunnyUI reports what radios heard. A simple sentence must be as true as the detail behind it.

- Say what was observed: `Heard 4 minutes ago`, not `Online`. `Heard directly, strong`, not `Working well`. `Project`
- Unknown, zero, and not heard are three different things, and the screen says which one it is. `Project`
- Say when something is old. The [freshness rules](foundations.md#freshness) decide what old means. `Project`
- Say how BunnyUI knows, one step in: who heard it, when, how many times, and what is missing. `Project`
- `Sent` does not mean `Delivered`. Without an answer, the result is unknown, and the screen says so. `Project`
- Hearing in one direction does not prove the other one. `Project`
- The number of radios that BunnyUI knows about is not the size of the mesh. `Project`

**Check:** for each sentence on the screen, name the stored fact that makes it true. If there is none, change the sentence.

## 8. One meaning for each color

| Color | It means | It never means |
| --- | --- | --- |
| Jade | You can select this, or it is selected. On the map also: heard lately, or a line of your own radio or the radio you opened | Healthy, or approved |
| Amber | This needs a look | A kind of radio |
| Red | It failed, or it will delete something | A weak signal |
| White, or black in the light theme | Your own radio | Anything else on the map |
| Blue | A line between other radios. On the map also: water | A protocol |
| Orange | A traceroute in progress | This needs a look |
| Gray | Supporting text, or old information | Switched off, without a word that says so |

- One color has one meaning in the whole application. `Guidance` [A-COLOR](sources.md#a-color)
- Color always comes with a word, a shape, or a pattern. A marker that needs a look also has an exclamation mark, because amber and jade are almost equally bright. `Standard` [W-COLOR](sources.md#w-color)
- Meshtastic and MeshCore differ by the shape of the marker and by the word on the radio's page. They do not use up a color. `Project`
- Use the roles of the [themes](foundations.md#themes). Never write a color into a component. `Project`

**Check:** look at the screen in shades of gray. Nothing is lost.

## 9. Always show where things stand

- Answer every tap within 0.1 seconds. After 1 second, show that work is going on. After 10 seconds, show how far it is and offer `Cancel`. `Evidence` [NN-TIME](sources.md#nn-time)
- When everything works, say little. When BunnyUI stops hearing a radio of its own, **every screen says so**, with one way to fix it. A lost connection must never look like a quiet mesh. `Project` `Evidence` [NN-TEN](sources.md#nn-ten)
- While loading, show what is already known, with its age. `Guidance` [A-LOADING](sources.md#a-loading)
- An empty screen says what will appear there, and offers the step that fills it. It never says "none" while it is still loading. `Evidence` [NN-EMPTY](sources.md#nn-empty)
- An error says what happened and what to do, next to where it happened, and keeps what was typed. `Evidence` [GOV-ERROR](sources.md#gov-error) [NN-ERROR](sources.md#nn-error) `Standard` [W-ERROR](sources.md#w-error)
- Check a form when it is sent, not while someone types. `Evidence` [GOV-VALIDATE](sources.md#gov-validate)
- An error stays until it is solved or closed. Only a small success may disappear by itself. `Evidence` [NN-NOTIFY](sources.md#nn-notify)
- Write the technical cause in the advanced section, for people who need to search for it. `Project`

**Check:** for each screen, show how it looks while loading, when empty, when old, when it fails, when a person is not allowed to do something, and with 5,000 radios.

## 10. Interrupt rarely

- Raise an alert only if the person can do something about it, and say what. `Guidance` [SRE](sources.md#sre)
- An alert names the radio, what happened, and when, and it leads to that radio. `Project`
- Group what belongs together. One lost connection is one alert, not one for each radio behind it. `Project`
- An alert ends by itself when its cause is gone. `Project`
- Everything else is information, and it waits where it belongs. Do not use a dialog to inform. `Guidance` [A-ALERTS](sources.md#a-alerts)
- Every alert can be turned off where it appears. `Project`

**Check:** count the alerts that a mesh of 229 radios would raise in a week. More than a few on one day means that the rule is wrong. `Guidance` [SRE](sources.md#sre)

## 11. Protect people and radios

- **The air is shared.** BunnyUI sends only when a person asks, or when a person turned on a rule. Before a rule that sends is turned on, show how often it will send. `Project`
- The label of a button that sends over the radio says so. If the other radio is reached only over MQTT, the label says "over MQTT". `Owner`
- Show the name of a channel, and its number only if it has no name. `Project`
- A region is a legal matter. If a radio has none, say so, and never guess it silently. `Standard` [MT-SETUP](sources.md#mt-setup) `Guidance` [MT-APPLE](sources.md#mt-apple)
- Say who can read a message before it is written. A channel with a public key is public. `Standard` [MT-CHANNEL](sources.md#mt-channel)
- Collect, keep, and share as little as the task needs, and leave sharing off. `Standard` [GDPR](sources.md#gdpr) `Guidance` [A-PRIVACY](sources.md#a-privacy) [HA-ONBOARD](sources.md#ha-onboard)
- Show a position only as exactly as the radio shared it. `Project`
- Prefer undo to a question. Ask first only when something cannot be undone or affects other people, and name the action on the button: `Delete conversation` and `Keep conversation`. `Evidence` [NN-CONFIRM](sources.md#nn-confirm)
- A saved password or key is never shown again. The screen says that one is saved, and offers to replace it. `Project`

**Check:** list everything that leaves this computer or goes on the air because of the new screen. The person knew about each item before it happened.

## 12. Works for everyone, on every screen

BunnyUI meets WCAG 2.2 at level AA. These are the parts that people get wrong most easily.

| Rule | Value | Basis |
| --- | --- | --- |
| Text contrast | At least 4.5:1. Aim for 7:1 for small text, above all in the dark theme | `Standard` [W-TEXT](sources.md#w-text) `Guidance` [A-DARK](sources.md#a-dark) |
| Contrast of controls, markers, and lines | At least 3:1 against what is next to them, including water and land | `Standard` [W-NONTEXT](sources.md#w-nontext) |
| Size of a control | 44 by 44 pixels. Never below 24 by 24 | `Guidance` [A-ACCESS](sources.md#a-access) `Standard` [W-TARGET](sources.md#w-target) |
| Fields | A visible label above (only the text field of a conversation has it inside), no example text inside, one column, and one shared left edge, width, and height | `Standard` [W-LABEL](sources.md#w-label) `Evidence` [GOV-INPUT](sources.md#gov-input) [NN-PLACEHOLDER](sources.md#nn-placeholder) [PENZO](sources.md#penzo) `Owner` |
| Two or three choices | Show them all, not a menu | `Evidence` [NN-FORMS](sources.md#nn-forms) |
| Text size | 14 pixels at least, and 16 or more in fields and sentences | `Project` |
| Narrow windows and zoom | Everything except the map works at 320 pixels, with no sideways scrolling | `Standard` [W-REFLOW](sources.md#w-reflow) |
| Larger spacing and text at 200% | Nothing is cut off | `Standard` [W-SPACING](sources.md#w-spacing) |
| Keyboard | Everything works, and the focused control is visible and never under the panel | `Standard` [W-FOCUS](sources.md#w-focus) |
| Live updates | One button pauses them | `Standard` [W-PAUSE](sources.md#w-pause) |
| Status messages | Announced without moving the focus | `Standard` [W-STATUS](sources.md#w-status) |
| Movement | Short, never repeated for each packet, and gone when the device asks for less motion. Only the [packet view](../features/packet-view.md) moves for each notable packet, because the person turns it on | `Guidance` [A-MOTION](sources.md#a-motion) `Owner` |
| Flashes | Never more than three in one second | `Standard` [W-FLASH](sources.md#w-flash) |

**One layout, two shapes.** Width decides, not the kind of device. `Guidance` [AND-SIZE](sources.md#and-size)

- **Wide:** the map fills the window, and one panel floats at the leading edge. Only one panel is open at a time.
- **Narrow:** the same panel becomes a sheet at the bottom. It has two heights, a handle, and a button or a `Back` that closes it, and it never opens over another sheet. `Guidance` [A-SHEETS](sources.md#a-sheets) `Evidence` [NN-SHEET](sources.md#nn-sheet)

**Check:** complete the task with a phone in one hand, then with only a keyboard, then with a screen reader. An automatic check finds only part of the problems.

## 13. AI helps and never decides

- Everything important works without AI. `Project`
- Label every answer that AI wrote. `Guidance` [A-AI](sources.md#a-ai)
- Show the stored facts behind an answer, one step in. The application adds them itself, because a model can invent a source. `Evidence` [NN-AI](sources.md#nn-ai)
- If there is too little data, say so instead of guessing. `Guidance` [PAIR](sources.md#pair)
- Say what the assistant can answer by offering a few real questions. `Guidance` [MS-AI](sources.md#ms-ai)
- AI never sends, deletes, or turns anything on. It can write a draft that a person checks. `Project` `Guidance` [MS-AI](sources.md#ms-ai)
- Say what goes to the provider and what it costs, before the first question. `Project`

**Check:** turn the provider off. The rest of the screen still makes sense.

## 14. One system

- Look for an existing component first. Build a new one only when nothing fits, and then for everyone to use. `Evidence` [GOV-CRITERIA](sources.md#gov-criteria)
- The same action has the same name, icon, and place everywhere. `Standard` [W-IDENT](sources.md#w-ident) `Evidence` [NN-TEN](sources.md#nn-ten)
- The second copy of a component or a style is the moment to share it. `Project`
- A plugin gets the same panel, the same steps for setup, and the same words. It brings no colors, fonts, or navigation of its own. `Project`
- When a rule here turns out to be wrong, change it here first, with its reason, and then in the application. `Project`

**Check:** the change adds no color, size, or component that exists already, and the design documents changed with it.

## Screen check

Copy this into the design record of each new or changed screen. An answer of "no" needs a reason that the owner accepts.

```text
Screen, and the one question it answers:

Simple      [ ] At most 70 words and 12 controls, or 50 and 5 for a setup step
            [ ] One main action, one collapsed section, and nothing nested in it
            [ ] Nothing that most people need is hidden
Setup       [ ] One question on each step, filled in, tested, and resumable
Defaults    [ ] Works if nothing is changed, and the table of defaults is updated
Words       [ ] Project words only, no paragraph of explanation, buttons are verbs
Place       [ ] Inside Map, Messages, Ask, or Settings
Map         [ ] Clear without the legend, nothing new covers it, and the list shows the same radios
Truth       [ ] Each sentence has a stored fact behind it
Color       [ ] Still clear in shades of gray
States      [ ] Loading, empty, old, failed, not allowed, not connected, 5,000 radios
Alerts      [ ] Each one has something to do
Safety      [ ] Nothing leaves the computer or goes on the air unannounced
Everyone    [ ] Phone, keyboard, screen reader, 320 pixels, 200% text, contrast
AI          [ ] Labeled, checkable, and optional
System      [ ] Existing components and tokens, documents updated
People      [ ] Someone who had not seen it completed the task
```

## Test with people

Rules catch known mistakes. Only people show whether a screen is easy, and a review by experts cannot replace them. `Evidence` [NN-REVIEW](sources.md#nn-review) Use a few people at a time, fix what they found, and test again. `Evidence` [NN-FIVE](sources.md#nn-five)

For a change to setup, the map, or navigation, ask three to five people, at least two of whom do not own a radio, to do these tasks without help:

1. Connect a radio.
2. Say which radio is yours, and which one needs a look.
3. Find one radio by name, and say when it was last heard.
4. Send a message, and say who can read it.
5. Get an alert when a radio goes quiet.

Record who completed each task, where they stopped, and the words that they used. The number of people and the tasks are `Project` choices.
