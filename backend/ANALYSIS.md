# Mesh analysis and weather

Status: M6 behavior. This guide describes implemented behavior, not a deployed service. The [mesh analysis architecture](../docs/architecture/mesh-analysis.md) owns the rules for evidence, privacy, and limits. The M6 brief records the proposal and the acceptance matrix.

BunnyUI calculates facts about the mesh itself. A language model can explain them, but it never calculates one, and everything except the written answer works without it.

## Processes

| Process | Owns |
| --- | --- |
| App: `services/analytics.py` | The facts: snapshot, link history, comparison, changes, patterns, and weather context. Each result reads one database snapshot |
| App: `runtime/analysis_worker.py`, a thread | The runs: tools, the outbound filter, the check of an answer, and the permissions of the person at each step |
| App: `services/weather.py` with `runtime/open_meteo.py` | The lookup of a town, only while an administrator waits for it |
| Connectors: `runtime/model_sender.py`, three threads | The provider key. Two threads send stored text to OpenRouter and store the reply. The third one checks the key and ends lost requests |
| Connectors: `runtime/weather_keeper.py`, a thread | The requests to Open-Meteo for weather. It adds what it receives and changes nothing |
| Worker: `runtime/analysis_maintenance.py` | The removal of old threads, spending records, weather, and radio settings |

A slow or failed provider delays only its own question. The app cannot open the key. The connectors cannot read a question as it was typed, the complete evidence, or the checked answer. They handle the filtered requests and the raw replies, and cannot change a stored request or its highest cost. The worker reads only IDs, states, and times. With several app processes, a run belongs to one of them at a time.

## API

| Request | Permission | Effect |
| --- | --- | --- |
| `GET /api/v1/analysis/snapshot`, `links`, `comparison`, `changes`, `patterns`, and `weather` | `analysis:use` and `observe:read` | Calculated facts, without a model |
| `GET /api/v1/analysis/availability` | The same | Whether a question can be asked, and why not |
| `POST /api/v1/analysis/preview` | The same | Stores a draft for 30 minutes, and returns the exact text of its first request. Nothing leaves |
| `POST /api/v1/analysis/runs` | Also `analysis:cloud` | Sends that draft |
| `GET /api/v1/analysis/runs/{id}` and `/payloads`, `POST .../cancel` | `analysis:use` and `observe:read` | The state, the answer, and every stored request, with whether it left |
| `GET /api/v1/analysis/threads`, and `GET` and `DELETE .../threads/{id}` | The same | Only the threads of the caller |
| `GET` and `PUT /api/v1/analysis/provider`, `PUT` and `DELETE .../provider/key` | `admin` | The model, the budgets, and the key. The key is never returned |
| `GET /api/v1/weather` | `admin`, or both `analysis:use` and `observe:read` | The sites and the state of their weather |
| `PUT /api/v1/weather/settings`, `POST /api/v1/weather/sites`, and `PUT` and `DELETE .../sites/{id}` | `admin` | Turns weather on or off, and manages sites |
| `POST /api/v1/weather/town-searches` | `admin` | Asks Open-Meteo once for towns with these words. Stores nothing |

Every read of a question also needs `observe:read`, because its facts and names describe the mesh.

**Export:** the JSON of `GET .../threads/{id}` and of `GET .../runs/{id}/payloads` is the supported export of a thread. Together they contain its questions, facts, answers, costs, and requests. Only the caller who asked can read them, and they contain no provider key. The CSV and NDJSON exports of the workspace do not contain questions.

**Whether a request left:** it did when `sent_at` is set. The code `model_outcome_unknown` without `sent_at` means that it may have left before a backup was restored. Any other request never left.

## Facts

- A result covers at most 31 days of detail. It never mixes detail with summaries of expired detail.
- A fact has a unit, a window, a sample count, its subject, and, where one applies, a denominator or the time with collection. A link always has a direction, an evidence type, and radio settings.
- A signal sample is one distinct observation of a link. A radio repeats a cached neighbor value in each of its reports, so an unchanged value counts once for as long as the radio can keep it. BunnyUI looks back until the value changed or paused, so the start of a period does not decide what counts. If the retained detail begins too late for that, the first report does not count. Every other reception counts, also when several arrive close together. Such samples are not independent, so a median shows the middle half of the values and never an error range.
- A change of the signal needs five samples on both sides, and the same source, link, evidence type, radio, and radio settings.
- A rate counts only the receptions from times with confirmed collection. A change of a rate also needs the same receivers in these times. A result lists each comparison that it left out, and why.
- A source that did not collect, or whose state is unknown, is part of each result. An unknown state is not a stop: a missing heartbeat of the collector is unknown, and only a reported stop is one.
- A node or link counts as gone only while every source that observed it still collects. It counts as new only if a source that observes it also collected before. A repeated neighbor value alone is no new link.
- A network filter places a source by its recorded sessions during the period. The present configuration counts only for a source without any record of that time.
- A pattern of the analytics API covers the period of the request. For a question, it covers the four weeks that end with the period of the question. Both use only hours in which the usual sources collected, and need at least four of the same hour of the cycle.
- A series uses full UTC hours, blocks of 6 hours, or days, so its first and last point can also describe time outside of the period. Series of the same period have the same times. A point of precipitation that misses a part of its time has no value. The facts contain the amount, with the time that it covers.
- The levels of the battery come from the packets of the selected sources, one for each packet.
- A result states its limits in words. `domain/analysis.py` holds all of them.

### The radio settings

For a direct Meshtastic source, BunnyUI records which radio it uses, the name of its preset, and a key. The key is a hash of the LoRa settings that change a link: the frequency, the modem, the power, the receiver, and what the radio ignores. If the name of the primary channel decides the frequency, the hash includes it. `radio_settings.py` in the Meshtastic plugin lists the fields. The key stays in the database, and no result, reply, export, or request contains it.

- Two periods with the same known key can be compared, also with custom settings. With another key, they are left out.
- Another frequency under the same preset is a change. The event then shows the same preset before and after. Custom settings show as `other`.
- An unknown key is neither equal to another key nor a change, also when the names of the presets differ. Records from before the key existed have none, so a period with such a record is never compared with another one. The first known key after an update is no event.
- If one link and source had several radios or settings in a result, their facts are numbered in `setup`, in the order of their first observation. The number says nothing about the radio.
- MQTT gateways and MeshCore devices report no settings. Their periods are compared, and the result says that a change could be hidden.

### The time of a view

A question keeps the time at which it was asked, and a later part of its thread can keep it too. A calculation then ends at that time. Weather and weather sites count from the time at which BunnyUI stored them, so a later forecast never enters an earlier view. Mesh records count by the time at which a source received them. A record that a source delivers late can therefore still enter an earlier view. Each result whose period ends less than 15 minutes before its time says that later records can change it.

## What leaves BunnyUI

Only the first three rows ever leave. Questions and weather are off until an administrator turns them on. The lookup of a town has no switch: it leaves only when an administrator presses `Look it up`, also while weather is off.

| Recipient | What it receives |
| --- | --- |
| OpenRouter and the provider that serves the model | The question after the filter, calculated facts with aliases such as `Node-1`, up to three earlier exchanges of the thread, and the fixed instructions |
| Open-Meteo | The place of each weather site, rounded to 0.1 degrees, which is about 11 km |
| Open-Meteo, for the lookup of a town | The words that the administrator typed, up to 80 characters |
| Nobody | Messages, native IDs, names, keys, exact positions, addresses, Tailscale names, and credentials |

One filter (`domain/outbound.py`) handles the question, the thread, and each result. It replaces the names and IDs that BunnyUI knows with aliases, and removes other IDs, coordinates, addresses, and links. Aliases stay the same in a thread. Before a request is stored for sending, `seal()` searches the complete text again, and an unknown field or a remaining name stops the run.

What the filter knows and finds:

- **Nodes:** the present name, up to 20 reported names and short names, also earlier ones, and the ID. A node without a reported short name is also known by the last four characters of its ID, because radios show them.
- **Other names:** sources, networks, and weather sites get an alias. Names of channels, rules, credentials, virtual nodes, and published devices, and the hosts, accounts, and topics of sources are removed.
- **Spelling:** case, spaces, hyphens, underscores, and periods inside a name do not matter, and neither do variants of an emoji. A name such as `Hilltop (Solar)` or `Bob's Cabin` is also found without its symbols and punctuation when at least three letters remain, or two in a script without spaces between words. In scripts without spaces between words, a name is also found inside a sentence.
- **Other identifiers:** node IDs, keys, email and IP addresses, host names, links, coordinates, and plus codes. A coordinate is found by a label such as `lat`, a degree sign, a compass letter, four decimals, or a second number beside it: with at least two decimals after a comma, a semicolon, a slash, or a space, and with at least three also after a hyphen or "and".

What it does not find: a description of a place or a person in other words, a misspelled name, letters of another script that only look alike, a part of a name, coordinates in other forms (such as whole numbers without a label), and the quoted text of a message. The preview shows the exact text, so read it before you send it.

Some words are ambiguous. The filter prefers privacy where a number or a word really is a name:

- A number such as `2026` becomes an alias when a node has that name or short name, also when the short name is only the end of its ID. It stays inside a date, a time, or a decimal number. If the node reported another short name, an end of only digits or only letters is not its name.
- Two numbers of up to 180 with two decimals, such as `7.25, 8.50`, look like a coordinate and are removed. With a unit after them, such as dB, V, or MHz, they stay.
- A native number below 10,000 is not searched, so "the last 12 hours" stays as it is.
- A name of one or two characters must have the same case. Common words, preset names, and names of only punctuation are never replaced.

Aliases do not make data anonymous. The times and the signal of a mesh can identify it.

Each request to OpenRouter sets `zdr: true`, `data_collection: "deny"`, `require_parameters: true`, and the highest accepted price. BunnyUI sets no fallback model.

### The last check before a request leaves

Directly before each attempt, also before a retry, the connectors read one database snapshot. The request leaves only if all of this is true:

- The question still waits for it, and its five minutes have not passed.
- The session or the credential of the person has not expired or been revoked.
- The provider is on, and its present key is usable and has not expired.

Otherwise nothing leaves, and the attempt costs nothing. A change in the short time between this check and the connection cannot stop the request. After a cancel or a deletion, a request that already left can still cost money.

A revocation of a session or a credential, a sign-out, and an owner recovery end the open questions of that access at once, with the code `analysis_access_changed`. Threads of the owner stay, and the next session can read them.

A start sends the text of its preview, so it refuses a preview with `analysis_preview_expired` when that text is out of date: after 30 minutes, after a change of the model, after another question of the same thread, or when BunnyUI has learned a name that the text contains.

## Cost

| Limit | Value |
| --- | --- |
| One question, one day, and one month (UTC) | 1, 5, and 25 USD, set by an administrator |
| Model turns, tool calls, and repairs of a question | 6, 12, and 1 |
| Time of a question, and of one request | 5 minutes, and 100 seconds |
| Input and output of one request | 96,000 bytes and 6,000 tokens |
| Questions that run at the same time | 6, and 2 for each person |

- A start reserves the limit of one question. When the question ends, its cost replaces the reservation. A request without a reported cost counts as its highest cost.
- An open reservation counts in the present day and month, also when the question started before midnight. A cost counts in the day and month in which the question ended, and stays there after a deletion.
- A request is taken once and is never sent again after a stop. If its result is lost, the question ends as `model_outcome_unknown` at the highest cost of that request.
- If the database is away when a reply arrives, the connectors try to store it for one minute, or once more after a stop signal.
- One retry follows only a refusal that cost nothing: too many requests, or an overloaded provider. It has the same text. The repair of a refused answer is another request, which counts toward the turns and the cost.
- The provider key must have its own spending limit. BunnyUI refuses a key without one.
- **A provider key of your own at OpenRouter:** if the OpenRouter account holds a key for a provider, such as OpenAI, then OpenRouter sends matching requests through it. The provider charges that account, and OpenRouter reports only its fee, often 0. BunnyUI adds the reported provider charge to the cost. The limit of the OpenRouter key counts these requests only when its setting `include_byok_in_limit` is on.

## Answers

A model answers with a fixed structure. `check()` in `domain/analysis_answers.py` reads it before a person sees it. Some of its rules are exact, and the others only recognize common wording.

**Exact:**

- Every cited ID exists in the evidence of the run. A name such as `E3` without brackets is a reference too.
- A placeholder such as `[[E3]]` becomes a value that BunnyUI calculated, with its unit. The model cannot change it, and a field that a fact does not have is refused.
- The structure, the kinds of findings, the rule templates, and the names such as `Node-1` come from closed lists. An observed finding cites no weather value, and a forecast finding cites a forecast.
- A rule template stays only if the question asks for a rule or an alert. It opens as an inactive draft.

**Recognized by wording, in English, in every sentence of an answer:**

| Module in `domain/` | What it compares |
| --- | --- |
| `analysis_quantities.py` | A number that the model wrote, with the value, scale, sign, and unit of a cited fact, and the metric that a sentence names beside a value |
| `analysis_times.py` | A date or time, with the period of the value beside it, the issue time of a forecast, or the point of a series that the model received |
| `analysis_claims.py` | The direction of a link, a rise or a fall, an absence, the collection of a source in its period, a cause of what the mesh did, an outage, rain instead of precipitation, and an action that BunnyUI did not do |
| `analysis_passages.py` | What a denial or a word such as "may" applies to. An unclear denial does not permit a cause or an outage |

When a sentence has several values, a value belongs to a direction, a date, or a weather product only if they take turns, such as "8 dB from Node-1 to Node-2 and 2 dB from Node-2 to Node-1". In another order, the checks only require that each value was cited.

A reason such as "because" is accepted only for the records, and never for what the mesh did: why BunnyUI gives no value, how something is counted, or that the records are empty during a cited stop of the same source. A "no" before such a word denies what happened, and not the reason: "No packets arrived because rain fell" is refused.

A false statement in unusual words can pass these, and a true one can be refused. `test_true_answers.py` holds true sentences in the style of both models for each question of the evaluation: a change of a check must refuse none of them. A model must also pass the evaluation, and a person can open the evidence of each value. `analysis_display.py` puts the names and values into a checked answer.

A refused answer gets one repair, which offers the model only the answer tool. After that, the run ends as `incomplete` and shows its facts without the text.

A model gets all times and the hours of a pattern in UTC, because BunnyUI does not know the time zone of the person. An answer that calls them local time is refused. A long result shares its places between totals, collection, signal, and the other facts, keeps a change together with its two values, and says for each section how much it left out.

### Models

`MODELS` in `domain/analysis_runs.py` lists the models that an administrator can choose. A model belongs there only while it passes the evaluation and a person has read its answers. Repeat the evaluation after a change of a model, its prices, the instructions, the tools, or the form of a result, and increase `PROMPT_VERSION`.

```sh
uv run --locked python scripts/evaluate_analysis.py --key-file <file with OPENROUTER_API_KEY> \
    --database <state>/connection.json --model anthropic/claude-sonnet-5.6 --limit-usd 25
```

- **Before it sends anything**, it runs the tests of the gates, such as lost permissions, budgets, and private values. If one of them fails, is skipped, or is missing, nothing leaves. Options for pytest in the environment have no effect.
- **Questions:** it asks 24 of them about fictional meshes, and judges each claim with its value, metric, subject, direction, and period. Both answers of the follow-up conversation count.
- **Money:** `--limit-usd` covers every run in `.cache/bunny-ui/evaluation/ledger.jsonl` together, not only this one. A request that could pass the limit is not sent. The report states the known cost, the amount that is held for requests without a known cost, and their sum, which is the most that the pass can have cost.
- **The report** names the exact instructions, checks, and judge with a digest. A pass does not count for changed ones.

The judge finds only the errors that it looks for. A person reads the answers too. Each reading is recorded with its date and its reader, so that the reading of a tool never counts as that of a person. The same command judges a stored report again, and sends nothing:

```sh
uv run --locked python scripts/evaluate_analysis.py --judge <report> \
    --reader "<name>" --reading "<conclusion>"
```

The database must be an owned test database. `--model` and `--database` can appear more than once. Reports stay in `.cache/bunny-ui/evaluation/`.

## Weather

- An administrator adds up to 20 sites. BunnyUI stores and sends only the rounded place. A site cannot move, because its history belongs to its place.
- A node uses the nearest site within 20 km of the position that it had at that time. A position that an operator set counts from then until its removal. The hour in which the site changes belongs to neither one. The forecast of the next hours uses its last known position. A node without a position has no weather.
- The forecast is a single run of ECMWF IFS. The reanalysis is ERA5, which appears some days later. Neither one fills a gap of the other, and a later forecast never replaces an earlier one.
- Every value describes a model's grid cell, not a sensor. An amount of precipitation belongs to an interval, is no rate, and can be snow.
- A value covers the time from its first to its last known hour, and its number of samples says how many of these hours are known. A change of the provider, its model, or its grid cell starts another value.
- Open-Meteo's free service is for non-commercial use and fewer than 10,000 counted calls a day. A request for more than two weeks counts as several calls, and BunnyUI asks for up to 31 days of the reanalysis at once. Its data has the CC BY 4.0 license, so every view names it.

### Adding a place

The page `Add a place` offers three ways:

- **`Where my radio is`:** one choice for each own radio with a known place, reported or set by hand. The first one is chosen already, and a radio with a working connection comes first. The browser reads the places from `GET /api/v1/workspace`, so nothing leaves BunnyUI for this step.
- **`A town or city`:** the first choice when no own radio has a place. BunnyUI looks up the words and offers up to five towns with their region and country.
- **`Coordinates`:** the last choice.

Each way stores the same: a name and the rounded place. BunnyUI does not keep which way was used, or that the place came from a radio. A site does not follow a radio that moves.

The lookup of a town:

- The app sends it, not the connectors. A person waits for the answer, and a request through the database would store the words.
- It goes to one fixed address, `geocoding-api.open-meteo.com`, without a key, a redirect, or a proxy from the environment. It may take 10 seconds, and its answer may have 256 KiB.
- One app process sends at most 10 lookups in a minute and 200 in a day. It counts them in memory, so a restart starts again. After a refusal for too many requests, it waits as long as the provider says, from one minute to one day, or a minute.
- BunnyUI checks each value of the answer, and refuses an answer with another form. The words are in no log, no error, and no table. Only the place that the person adds is stored.
- Open-Meteo takes its towns from GeoNames, so `What BunnyUI sends` names both.

**Checked with real answers** on December 27, 2026, with two lookups of a large city: the form of an answer with towns, and an answer without any, which has no `results` field. **Not verified:** the form of an answer after too many requests.

### Requests

- For each site, BunnyUI asks for the latest forecast run, one run of each of the last 7 days, and the reanalysis of the last 90 days. A day without any value is asked for again.
- A process claims a request before it sends it, so two connector processes during a restart do not ask for the same answer. Directly before a request, it reads again whether weather is on, whether the provider asked for a wait, and whether the site still exists. Otherwise the place does not leave. A change in the short time between this check and the connection cannot stop the request. An answer for a deleted site is dropped.
- A failed product of a site waits an hour, and the other product goes on. After a refusal for too many requests, no site asks for anything. BunnyUI then waits as long as the provider says, from one minute to one day, or an hour. Of two such answers, the one with the later end counts.
- Weather stays for 400 days. New requests stop when BunnyUI is short of storage, or when weather fills 2 percent of the storage limit. They go on when the stored values fill less than three quarters of that share.

- A forecast request names the run and `forecast_hours`. Open-Meteo refuses a first and a last hour together with a run, although its documentation does not say so. In a real answer, the first hour of a run had no gusts, no precipitation, and no radiation, and these stay missing.
- An answer with another unit, another time, or a missing field is refused, and the state of the site shows the reason. A run that is not published yet has its own reason, and BunnyUI asks again after an hour.

**Checked with real answers** on December 26, 2026, for one place in the open Atlantic Ocean: both addresses and models, the units, the times, the cell, and the missing values of recent days. `backend/tests/analysis/open_meteo_answers.json` keeps the answers for the tests. **Not verified yet:** whether a run is always complete after 7 hours (the checked one was 11 hours old), that ERA5 has no gusts, and the form of an answer after too many requests. No weather of a real site was requested.

## Retention

| Data | Kept |
| --- | --- |
| A draft that nobody sent | 30 minutes |
| A thread, with its questions, texts that left, evidence, and answers | 90 days after its last question, or until its owner deletes it |
| The cost of each question, without its text | 400 days |
| Weather | 400 days |
| The names that a node reported, for the filter | Until the node is removed, and at most the latest 20 for each node |

A deletion here does not delete anything at the provider. Backups keep a thread until they expire.

## Fixture mode

The authored replay uses a scripted model and authored weather. The lookup of a town has scripted answers too: fictional towns, and none for words that start with `nowhere`. Its connectors have no provider, so a stored key is never opened there. The model drafts a rule only for the question "Alert me when a node goes silent." It needs no key and contacts nobody. Tests use the same scripts, and no test sends a request to a real host.
