# Sources for the design principles

Every source below was opened on December 26, 2026, and every quotation was compared with the text of its page. Quotation marks and capital letters at the start of a quotation are normalized. The [principles](principles.md) cite these IDs.

A source supports a principle. It does not replace a test with people who use BunnyUI. Read the last column before you rely on one: a standard is a requirement, research is evidence, and platform guidance is the considered advice of one vendor.

To add a source, open the page, copy the sentence, and record its limits. Do not cite a page from memory or from a search result.

## Simplicity, disclosure, and defaults

| ID | Source | What it says | Kind |
| --- | --- | --- | --- |
| <a id="nn-disclose"></a>NN-DISCLOSE | [Progressive disclosure](https://www.nngroup.com/articles/progressive-disclosure/) | "designs that go beyond 2 disclosure levels typically have low usability because users often get lost when moving between the levels"<br>"the primary list can't contain too many options"<br>"label the button or link in a way that sets clear expectations" | Usability research |
| <a id="nn-minimal"></a>NN-MINIMAL | [Aesthetic and minimalist design](https://www.nngroup.com/articles/aesthetic-minimalist-design/) | "Every extra unit of information in an interface competes with the relevant units of information" | Usability research |
| <a id="nn-defaults"></a>NN-DEFAULTS | [The power of defaults](https://www.nngroup.com/articles/the-power-of-defaults/) | "pre-populate fields with the most common value if you can determine it in advance"<br>"making it important to optimize the default user experience, since that's what most users stick to" | Usability research |
| <a id="jachimowicz"></a>JACHIMOWICZ | [When and why defaults influence decisions, 2019](https://ideas.repec.org/a/cup/bpubpo/v3y2019i02p159-186_00.html) | "d = 0.68, 95% confidence interval = 0.53–0.83"<br>"several do not find a significant effect, and two even demonstrate negative effects"<br>Limit: Only the abstract was read. The studies cover choices such as savings and donations, not software settings. | Meta-analysis, 58 studies |
| <a id="shneiderman"></a>SHNEIDERMAN | [The eyes have it, 1996](https://www.cs.umd.edu/~ben/papers/Shneiderman1996eyes.pdf) | "Overview first, zoom and filter, then details-on-demand"<br>Limit: The author offers it as a summary of guidelines, not as a measured result. | Research paper |
| <a id="gov-details"></a>GOV-DETAILS | [Details component](https://design-system.service.gov.uk/components/details/) | "Do not use the details component to hide information that the majority of your users will need"<br>"There is evidence that some users avoid clicking the link to show more details" | Tested design system |
| <a id="gov-design"></a>GOV-DESIGN | [Government design principles](https://www.gov.uk/guidance/government-design-principles) | "Making something look simple is easy"<br>"The people who most need our services are often the people who find them hardest to use" | Public design principles |
| <a id="a-settings"></a>A-SETTINGS | [Settings](https://developer.apple.com/design/human-interface-guidelines/settings) | "Minimize the number of settings you offer"<br>"Aim to provide default settings that give the best experience to the largest number of people"<br>"Avoid using settings to ask for setup information you can get in other ways" | Platform guidance |

## Guided setup and forms

| ID | Source | What it says | Kind |
| --- | --- | --- | --- |
| <a id="nn-wizard"></a>NN-WIZARD | [Wizards](https://www.nngroup.com/articles/wizards/) | "Use wizards for novice users or infrequent processes (e.g., configuration or setup)"<br>"Allow users to exit the wizard midway and save state" | Usability research |
| <a id="gov-question"></a>GOV-QUESTION | [Question pages](https://design-system.service.gov.uk/patterns/question-pages/) | "only ask users for information you really need"<br>"Make sure to only ask for a piece of information once within a single journey" | Tested design system |
| <a id="gov-check"></a>GOV-CHECK | [Check answers](https://design-system.service.gov.uk/patterns/check-answers/) | "Show a single check answers page immediately before the confirmation screen for small to medium-sized transactions" | Tested design system |
| <a id="gov-input"></a>GOV-INPUT | [Text input](https://design-system.service.gov.uk/components/text-input/) | "All text inputs must have labels, and in most cases the label should be visible"<br>"Do not use placeholder text in place of a label, or for hints or examples" | Tested design system |
| <a id="gov-validate"></a>GOV-VALIDATE | [Validation](https://design-system.service.gov.uk/patterns/validation/) | "Do not validate when the user moves away from a field" | Tested design system |
| <a id="nn-forms"></a>NN-FORMS | [Web form design](https://www.nngroup.com/articles/web-form-design/) | "Limit the form to only 1 or 2 optional fields, and clearly label them as optional"<br>"Avoid drop-downs when there are only 2 or 3 options that could be displayed as radio buttons" | Usability research |
| <a id="nn-placeholder"></a>NN-PLACEHOLDER | [Placeholders in form fields](https://www.nngroup.com/articles/form-design-placeholders/) | "the best solution is to have clear, visible labels that are placed outside empty form fields" | Usability research |
| <a id="penzo"></a>PENZO | [Label placement in forms, 2006](https://www.uxmatters.com/mt/archives/2006/07/label-placement-in-forms.php) | "Placing a label above an input field works better in most cases, because users aren't forced to look separately at the label and the input field"<br>Limit: A small study. Later studies do not all agree, and no controlled study of single-column forms was found. | Small eye tracking study |
| <a id="ha-flow"></a>HA-FLOW | [Home Assistant: set up from the interface](https://contributors.home-assistant.io/core/quality-scale/config-flow/) | "The integration must be set up from the UI, with a config flow" | Rule of a comparable product |
| <a id="ha-discover"></a>HA-DISCOVER | [Home Assistant: discovery](https://contributors.home-assistant.io/core/quality-scale/discovery/) | "If the devices of the integration can be found on the network or on a bus, the integration supports discovery" | Rule of a comparable product |
| <a id="ha-test"></a>HA-TEST | [Home Assistant: test before saving](https://contributors.home-assistant.io/core/quality-scale/test-before-configure/) | "When the test fails, the flow shows the form again with an error that tells the user what went wrong" | Rule of a comparable product |
| <a id="ha-onboard"></a>HA-ONBOARD | [Home Assistant onboarding](https://www.home-assistant.io/getting-started/onboarding/) | "Onboarding continues at the step where you left off"<br>"Sharing is turned off by default" | Practice of a comparable product |
| <a id="mt-apple"></a>MT-APPLE | [Meshtastic for Apple devices: getting started](https://meshtastic.org/docs/software/apple/user/getting-started/) | "The first time the app opens, a short guided setup says what Meshtastic is"<br>"The page starts on the region matching your phone's region setting; confirm it, or change it if you are somewhere else" | Practice in the same field |
| <a id="a-onboard"></a>A-ONBOARD | [Onboarding](https://developer.apple.com/design/human-interface-guidelines/onboarding) | "Postpone nonessential setup flows or customization steps" | Platform guidance |
| <a id="w-redundant"></a>W-REDUNDANT | [WCAG 3.3.7 Redundant entry, level A](https://www.w3.org/WAI/WCAG22/Understanding/redundant-entry.html) | "Don't ask for the same information twice in the same activity" | Standard |

## Words, structure, and navigation

| ID | Source | What it says | Kind |
| --- | --- | --- | --- |
| <a id="nn-ten"></a>NN-TEN | [Ten usability heuristics](https://www.nngroup.com/articles/ten-usability-heuristics/) | "The design should always keep users informed about what is going on"<br>"The design should speak the users' language"<br>"Users should not have to wonder whether different words, situations, or actions mean the same thing"<br>"Minimize the user's memory load by making elements, actions, and options visible" | Usability research |
| <a id="gov-words"></a>GOV-WORDS | [Clear language](https://guidance.publishing.service.gov.uk/writing-to-gov-uk-standards/writing-guidelines/clear-language/) | "Try to split up sentences that are over 25 words long" | Public writing standard |
| <a id="ms-voice"></a>MS-VOICE | [Microsoft style guide: top 10 tips](https://learn.microsoft.com/en-us/style-guide/top-10-tips-style-voice) | "Shorter is always better"<br>"Default to sentence-style capitalization" | Vendor writing guide |
| <a id="a-writing"></a>A-WRITING | [Writing](https://developer.apple.com/design/human-interface-guidelines/writing) | "Check each word to be sure it needs to be there"<br>"it's almost always best to use a verb" | Platform guidance |
| <a id="nn-menu"></a>NN-MENU | [Hidden navigation study](https://www.nngroup.com/articles/hamburger-menus/) | "If your site has 4 or fewer top-level navigation links, display them as visible links"<br>"On desktop, people used the hidden menus in only 27% of the cases" | Usability study |
| <a id="w-nav"></a>W-NAV | [WCAG 3.2.3 Consistent navigation, level AA](https://www.w3.org/WAI/WCAG22/Understanding/consistent-navigation.html) | "occur in the same relative order each time they are repeated, unless a change is initiated by the user" | Standard |
| <a id="w-ident"></a>W-IDENT | [WCAG 3.2.4 Consistent identification, level AA](https://www.w3.org/WAI/WCAG22/Understanding/consistent-identification.html) | "Components that have the same functionality within a set of web pages are identified consistently" | Standard |

## Map, charts, and layout

| ID | Source | What it says | Kind |
| --- | --- | --- | --- |
| <a id="dw-text"></a>DW-TEXT | [What to consider when using text in data visualizations](https://www.datawrapper.de/blog/text-in-data-visualizations) | "Place the words that explain your chart elements as close to those elements as possible" | Practitioner guidance |
| <a id="dw-key"></a>DW-KEY | [Color keys](https://www.datawrapper.de/blog/color-keys-for-data-visualizations) | "Your readers won't know what a color indicates if you don't explain it to them"<br>"that explanation doesn't need to happen in the form of a key" | Practitioner guidance |
| <a id="a-maps"></a>A-MAPS | [Maps](https://developer.apple.com/design/human-interface-guidelines/maps) | "Cluster overlapping points of interest to improve map legibility"<br>"Keep the location on your map visible when displaying a place card" | Platform guidance |
| <a id="nn-maps"></a>NN-MAPS | [Maps on mobile devices, 2014](https://www.nngroup.com/articles/mobile-maps-locations/) | "is confusing to most users and should not be implemented"<br>"the default view should be the list layout"<br>Limit: About store finders on phones. The first sentence is about pins combined into a number. | Usability study |
| <a id="osm-credit"></a>OSM-CREDIT | [Attribution guidelines](https://osmfoundation.org/wiki/Licence/Attribution_Guidelines) | "The attribution format should not require individuals to interact with the map or produced work to see the attribution" | License rule |
| <a id="ofm"></a>OFM | [OpenFreeMap](https://openfreemap.org/) | "there are no limits on the number of map views or requests"<br>"The free public instance comes with no SLA guarantees or personalized support" | Provider terms |
| <a id="nn-charts"></a>NN-CHARTS | [Choosing chart types](https://www.nngroup.com/articles/choosing-chart-types/) | "People need to compare a number against another number in order to interpret it"<br>"bar charts, line charts, and scatter plots are easiest to understand" | Usability research |
| <a id="a-layout"></a>A-LAYOUT | [Layout](https://developer.apple.com/design/human-interface-guidelines/layout) | "Use progressive disclosure to make layouts cleaner and easier to interact with" | Platform guidance |
| <a id="a-sheets"></a>A-SHEETS | [Sheets](https://developer.apple.com/design/human-interface-guidelines/sheets) | "Display only one sheet at a time from the main interface"<br>"Include a grabber in a resizable sheet" | Platform guidance |
| <a id="nn-sheet"></a>NN-SHEET | [Bottom sheets](https://www.nngroup.com/articles/bottom-sheet/) | "they should not be used on top of other bottom sheets or for displaying lengthy content"<br>"We recommend providing a clear Close button" | Usability research |
| <a id="and-size"></a>AND-SIZE | [Window size classes](https://developer.android.com/develop/ui/compose/layouts/adaptive/use-window-size-classes) | "Most apps can build an adaptive UI by considering only the width window size class" | Platform guidance |

## Color, touch, motion, and access

| ID | Source | What it says | Kind |
| --- | --- | --- | --- |
| <a id="w-text"></a>W-TEXT | [WCAG 1.4.3 Contrast (minimum), level AA](https://www.w3.org/WAI/WCAG22/Understanding/contrast-minimum.html) | "The visual presentation of text and images of text has a contrast ratio of at least 4.5:1" | Standard |
| <a id="w-nontext"></a>W-NONTEXT | [WCAG 1.4.11 Non-text contrast, level AA](https://www.w3.org/WAI/WCAG22/Understanding/non-text-contrast.html) | "Ensure meaningful visual cues achieve 3:1 against the background" | Standard |
| <a id="w-color"></a>W-COLOR | [WCAG 1.4.1 Use of color, level A](https://www.w3.org/WAI/WCAG22/Understanding/use-of-color.html) | "Color is not used as the only visual means of conveying information" | Standard |
| <a id="w-target"></a>W-TARGET | [WCAG 2.5.8 Target size (minimum), level AA](https://www.w3.org/WAI/WCAG22/Understanding/target-size-minimum.html) | "The size of the target for pointer inputs is at least 24 by 24 CSS pixels"<br>"It is essential to show the pins at the correct map location, therefore the Essential exception applies" | Standard |
| <a id="w-drag"></a>W-DRAG | [WCAG 2.5.7 Dragging movements, level AA](https://www.w3.org/WAI/WCAG22/Understanding/dragging-movements.html) | "For any action that involves dragging, provide a simple pointer alternative" | Standard |
| <a id="w-reflow"></a>W-REFLOW | [WCAG 1.4.10 Reflow, level AA](https://www.w3.org/WAI/WCAG22/Understanding/reflow.html) | "Vertical scrolling content at a width equivalent to 320 CSS pixels"<br>"the exception only applies to that section" | Standard |
| <a id="w-focus"></a>W-FOCUS | [WCAG 2.4.11 Focus not obscured, level AA](https://www.w3.org/WAI/WCAG22/Understanding/focus-not-obscured-minimum.html) | "the component is not entirely hidden due to author-created content" | Standard |
| <a id="w-pause"></a>W-PAUSE | [WCAG 2.2.2 Pause, stop, hide, level A](https://www.w3.org/WAI/WCAG22/Understanding/pause-stop-hide.html) | "there is no five second exception for auto-updating" | Standard |
| <a id="w-flash"></a>W-FLASH | [WCAG 2.3.1 Three flashes or below threshold, level A](https://www.w3.org/WAI/WCAG22/Understanding/three-flashes-or-below-threshold.html) | "flashes more than three times in any one second period" | Standard |
| <a id="w-status"></a>W-STATUS | [WCAG 4.1.3 Status messages, level AA](https://www.w3.org/WAI/WCAG22/Understanding/status-messages.html) | "presented to the user by assistive technologies without receiving focus" | Standard |
| <a id="w-error"></a>W-ERROR | [WCAG 3.3.1 Error identification, level A](https://www.w3.org/WAI/WCAG22/Understanding/error-identification.html) | "the item that is in error is identified and the error is described to the user in text" | Standard |
| <a id="w-label"></a>W-LABEL | [WCAG 3.3.2 Labels or instructions, level A](https://www.w3.org/WAI/WCAG22/Understanding/labels-or-instructions.html) | "Labels or instructions are provided when content requires user input" | Standard |
| <a id="w-spacing"></a>W-SPACING | [WCAG 1.4.12 Text spacing, level AA](https://www.w3.org/WAI/WCAG22/Understanding/text-spacing.html) | "Line height (line spacing) to at least 1.5 times the font size" | Standard |
| <a id="a-color"></a>A-COLOR | [Color](https://developer.apple.com/design/human-interface-guidelines/color) | "Avoid using the same color to mean different things" | Platform guidance |
| <a id="a-dark"></a>A-DARK | [Dark mode](https://developer.apple.com/design/human-interface-guidelines/dark-mode) | "strive for a contrast ratio of 7:1, especially in small text"<br>"In rare cases, consider using only a dark appearance in the interface" | Platform guidance |
| <a id="nn-dark"></a>NN-DARK | [Dark mode or light mode, 2020](https://www.nngroup.com/articles/dark-mode/) | "in users with normal vision, light mode leads to better performance most of the time"<br>"we strongly recommend that designers allow users to switch to dark mode if they want to" | Review of studies |
| <a id="a-access"></a>A-ACCESS | [Accessibility](https://developer.apple.com/design/human-interface-guidelines/accessibility) | "Convey information with more than color alone"<br>Limit: Its tables give 44 by 44 points as the default size of a control, and 28 by 28 as the minimum. | Platform guidance |
| <a id="a-motion"></a>A-MOTION | [Motion](https://developer.apple.com/design/human-interface-guidelines/motion) | "Make motion optional"<br>"generally avoid adding motion to UI interactions that occur frequently" | Platform guidance |

## Status, errors, and alerts

| ID | Source | What it says | Kind |
| --- | --- | --- | --- |
| <a id="nn-time"></a>NN-TIME | [Response times](https://www.nngroup.com/articles/response-times-3-important-limits/) | "0.1 second is about the limit for having the user feel that the system is reacting instantaneously"<br>"1.0 second is about the limit for the user's flow of thought to stay uninterrupted"<br>"Anything slower than 10 seconds needs a percent-done indicator" | Usability research |
| <a id="nn-error"></a>NN-ERROR | [Error messages](https://www.nngroup.com/articles/error-message-guidelines/) | "Display the error message close to the error's source"<br>"Let users correct errors by editing their original action instead of starting over" | Usability research |
| <a id="gov-error"></a>GOV-ERROR | [Error message component](https://design-system.service.gov.uk/components/error-message/) | "explain what went wrong and how to fix it"<br>"Do not clear any form fields" | Tested design system |
| <a id="nn-empty"></a>NN-EMPTY | [Empty states](https://www.nngroup.com/articles/empty-state-interface-design/) | "Do not default to totally empty states"<br>"Provide direct pathways (i.e., links) to getting started with key tasks" | Usability research |
| <a id="nn-confirm"></a>NN-CONFIRM | [Confirmation dialogs](https://www.nngroup.com/articles/confirmation-dialog/) | "Use a confirmation dialog before committing to actions with serious consequences"<br>"Do not use confirmation dialogs for routine actions" | Usability research |
| <a id="nn-notify"></a>NN-NOTIFY | [Indicators, validations, and notifications](https://www.nngroup.com/articles/indicators-validations-notifications/) | "would be a bad way to implement an error message, be it validation or otherwise"<br>Limit: The sentence is about messages that disappear by themselves. | Usability research |
| <a id="a-loading"></a>A-LOADING | [Loading](https://developer.apple.com/design/human-interface-guidelines/loading) | "Show something as soon as possible" | Platform guidance |
| <a id="a-alerts"></a>A-ALERTS | [Alerts](https://developer.apple.com/design/human-interface-guidelines/alerts) | "Avoid using an alert merely to provide information" | Platform guidance |
| <a id="sre"></a>SRE | [Monitoring distributed systems](https://sre.google/sre-book/monitoring-distributed-systems/) | "Every page should be actionable"<br>"I can only react with a sense of urgency a few times a day before I become fatigued"<br>Limit: Written for engineers on call. BunnyUI uses the same idea for people who watch a mesh. | Engineering practice |

## Radios, privacy, and AI

| ID | Source | What it says | Kind |
| --- | --- | --- | --- |
| <a id="mt-setup"></a>MT-SETUP | [Meshtastic: initial configuration](https://meshtastic.org/docs/getting-started/initial-config/) | "In order to start communicating over the mesh, you must set your region" | Rule of the radio system |
| <a id="mt-channel"></a>MT-CHANNEL | [Meshtastic: channels](https://meshtastic.org/docs/configuration/radio/channels/) | "anyone can listen to messages encrypted by them"<br>"the firmware limits precision to 15 bits"<br>Limit: The page puts 15 bits at about 729 meters. | Rule of the radio system |
| <a id="mt-mesh"></a>MT-MESH | [Meshtastic: mesh algorithm](https://meshtastic.org/docs/overview/mesh-algo/) | "For meshes larger than 40 nodes (nodes seen in the past 2 hours), the firmware scales back position and telemetry intervals" | Rule of the radio system |
| <a id="mt-ble"></a>MT-BLE | [Meshtastic: Bluetooth settings](https://meshtastic.org/docs/configuration/radio/bluetooth/) | "RANDOM_PIN generates a random PIN during runtime." | Rule of the radio system |
| <a id="gdpr"></a>GDPR | [GDPR article 25](https://gdpr-info.eu/art-25-gdpr/) | "by default, only personal data which are necessary for each specific purpose of the processing are processed"<br>Limit: Used as a sound rule, not as a legal opinion about BunnyUI. | Law, European Union |
| <a id="a-privacy"></a>A-PRIVACY | [Privacy](https://developer.apple.com/design/human-interface-guidelines/privacy) | "Request access only to data that you actually need" | Platform guidance |
| <a id="ms-ai"></a>MS-AI | [Guidelines for human-AI interaction](https://www.microsoft.com/en-us/research/articles/guidelines-for-human-ai-interaction-eighteen-best-practices-for-human-centered-ai-design/) | "Make clear what the system can do"<br>"Support efficient correction" | Research guidelines |
| <a id="pair"></a>PAIR | [People and AI guidebook: explainability and trust](https://pair.withgoogle.com/chapter/explainability-trust/) | "Tell the user when a lack of data might mean they'll need to use their own judgment"<br>Limit: The page was too long to read whole. | Research guidelines |
| <a id="nn-ai"></a>NN-AI | [Explainable AI in chat interfaces](https://www.nngroup.com/articles/explainable-ai/) | "citations are often hallucinated and point to nonexistent URLs" | Usability research |
| <a id="a-ai"></a>A-AI | [Generative AI](https://developer.apple.com/design/human-interface-guidelines/generative-ai) | "Clearly identify when and where you use AI" | Platform guidance |

## Checking the design

| ID | Source | What it says | Kind |
| --- | --- | --- | --- |
| <a id="nn-five"></a>NN-FIVE | [Why you only need to test with five users](https://www.nngroup.com/articles/why-you-only-need-to-test-with-5-users/) | "The best results come from testing no more than 5 users and running as many small tests as you can afford" | Usability research |
| <a id="nn-review"></a>NN-REVIEW | [Heuristic evaluation](https://www.nngroup.com/articles/how-to-conduct-a-heuristic-evaluation/) | "heuristic evaluations cannot replace user research" | Usability research |
| <a id="gov-criteria"></a>GOV-CRITERIA | [Criteria for a new component](https://design-system.service.gov.uk/community/contribution-criteria/) | "There is evidence that this component or pattern would be useful for many teams or services" | Tested design system |

## Where sources disagree

| Question | Sources | BunnyUI's choice |
| --- | --- | --- |
| Dark or light | NN-DARK reports that people with normal vision usually read better in light mode, and A-DARK calls a dark-only app a rare case. | Dark, because the owner chose it. Small text gets more contrast than the minimum, and colors stay in roles so that a light theme can follow. |
| Combining map markers into a number | A-MAPS recommends it. NN-MAPS found that it confused people in store finders. | Combine only markers that would overlap, and always show the list of the same radios beside the map, so nobody needs the number to find a radio. Test this one with people. |
| Map first or list first on a phone | NN-MAPS recommends the list. | Both: the map above, and the list in the half-height sheet below. |
| Examples inside empty fields | Some guides allow them. GOV-INPUT and NN-PLACEHOLDER advise against them. | None. A visible label, and one short hint outside the field when it is needed. |
| Contractions such as "don't" | MS-VOICE encourages contractions. GOV-WORDS avoids the negative ones. | Avoid negative contractions in the interface. |
| Progress shown in a guided setup | NN-WIZARD shows the steps. GOV-QUESTION adds a progress indicator only if research shows that it helps. | None for three steps or fewer. The button names what comes next. |

## Looked for and not used

- No study was found that compares a map legend directly with labels on the map. The rule against a permanent legend rests on DW-TEXT, DW-KEY, and the owner's feedback.
- No controlled study was found that proves that one column of fields is faster. The rule rests on NN-FORMS, a small study (PENZO), and the owner's feedback about misaligned fields.
- No published study of beginners who use Meshtastic apps was found.
- The current draft of the Design Tokens format tells readers not to implement it, so [tokens.json](tokens.json) keeps the project's own format.
