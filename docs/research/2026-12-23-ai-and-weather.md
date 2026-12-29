# AI and weather research

Prepared December 23, 2026. This research adds a mesh analysis assistant to the existing architecture and approved interface. No mesh-analysis inference request, account connection, production data export, weather query for a real node, or radio operation was performed. Provider documentation and public model metadata were inspected. A separate built-in image-generation call produced the synthetic UI reference.

## Recommended use

Use AI to turn bounded, reproducible application findings into explanations and follow-up questions. Start with current-mesh Q&A, directional-link comparisons, change summaries, historical patterns, and weather context. Deterministic application services compute counts, rates, comparisons, coverage, and charts. The model selects approved queries and explains returned evidence. It does not calculate the authoritative statistics, invent a propagation forecast, or own automation execution.

This is a product recommendation, not a model-quality benchmark. The owner's request confirms the capability; provider choice, model choice, budgets, and data-sharing policy remain engineering/configuration decisions. The [architecture](../architecture/mesh-analysis.md) and [feature design](../design/features/mesh-analysis.md) define the contracts.

## Provider options

| Option | Fit for BunnyUI | Tradeoff |
| --- | --- | --- |
| OpenRouter | Recommended first adapter and evaluation gateway. Compare multiple model families through one integration, with explicit model/provider routing. | Additional intermediary and routing-policy surface. Validate tool/schema support per endpoint and keep privacy constraints on fallback routes. |
| Direct Anthropic API | Good alternative when Claude is the evaluated winner or the owner's account policy favors direct access. | One model family and a separate adapter, including its native tool/output semantics. |
| Direct OpenAI API | Good alternative for the same typed-tool, structured-answer workflow. | Separate adapter; application-state storage controls do not by themselves establish zero retention. |
| Local inference | Useful future adapter when offline/private processing is a concrete priority. | Hardware capacity, tool reliability, model licensing, and measured quality are unknown on this host. Do not make a local model a first-release hardware requirement. |

Do not couple the domain to any provider's conversation store, hosted agent runtime, or proprietary tool state. Start with one bounded tool loop in the Python service and a small provider port. A general agent framework, vector database, fine-tuning pipeline, and continuously running model are not justified by the initial numeric-data workflows.

OpenRouter supports schema outputs on compatible endpoints and can require parameter support during routing. Its routing preferences are relevant to reproducibility, cost, and permitted data handling. [Structured outputs](https://openrouter.ai/docs/guides/features/structured-outputs), [provider selection](https://openrouter.ai/docs/guides/routing/provider-selection)

Anthropic documents structured output and strict tool-use support. OpenAI documents strict function schemas and structured answers. These constrain shape, not factual truth; server-side semantic validation and source checking remain required. [Claude structured outputs](https://platform.claude.com/docs/en/build-with-claude/structured-outputs), [OpenAI function calling](https://developers.openai.com/api/docs/guides/function-calling), [OpenAI structured outputs](https://developers.openai.com/api/docs/guides/structured-outputs)

## Current evaluation candidates

The [public catalog snapshot](2026-12-23-ai-model-candidates.json) records exact candidate IDs, advertised capabilities, per-token pricing, endpoint metadata, and retrieval time. The catalog contained 488 entries at retrieval. Selected candidates advertise tools and structured outputs at model level; endpoint support varies. No private API key was used.

| Candidate ID | Intended evaluation role | Input / output USD per million tokens at retrieval |
| --- | --- | --- |
| `anthropic/claude-sonnet-5.6` | First candidate for balanced interactive analysis and explanations. | 2.00 / 10.00 |
| `openai/gpt-6.2-sol` | Alternative analysis candidate on the same fixtures. | 2.00 / 10.00 |
| `google/gemini-helium` | Additional quality/latency/cost comparison through the gateway. | 1.50 / 7.50 |
| `openai/gpt-6.1-terra` | Lower-price candidate for simple summaries after passing the same correctness gates. | 1.00 / 5.00 |

These are OpenRouter catalog prices, not a direct-provider quote or a total invoice estimate. Cache, reasoning, routing, and other billable usage can change actual cost. A hypothetical single 8,000-input/1,000-output-token call at the first candidate's listed rates is USD 0.026 before other charges. A tool loop can make multiple billable calls. Recheck catalog metadata and actual eligible endpoints at implementation time. [Public models endpoint](https://openrouter.ai/api/v1/models)

Start evaluation with Sonnet and the OpenAI alternative; keep the other candidates available if cost or latency justifies them. Select and pin a concrete tested model configuration only after the BunnyUI evaluation gate. Record the requested ID and actual returned model/provider or upstream revision when available. A fixed-looking ID is not a promise that an upstream revision never changes. Avoid an unconstrained auto-router or a moving `latest` alias as the default.

## Privacy findings that affect the design

The current OpenRouter documentation distinguishes ZDR, Safety Retention, and Retention and Training. `zdr: true` follows account/guardrail settings and can still allow Safety Retention endpoints unless those settings require ZDR only. Do not label a connection as no-retention based on that request field alone. The published policy also describes exceptions; present the effective policy rather than promising absolute non-retention. [OpenRouter retention controls](https://openrouter.ai/docs/guides/features/zdr)

Direct OpenAI documents distinct abuse-monitoring and application-state retention. `store: false` controls application storage and is not a substitute for approved retention arrangements. Anthropic also documents feature/model-specific data handling. Validate the chosen account, model, endpoint, caching, and optional features before displaying a retention claim. [OpenAI data controls](https://developers.openai.com/api/docs/guides/your-data), [Claude API and data retention](https://platform.claude.com/docs/en/manage-claude/api-and-data-retention)

BunnyUI should export minimized aggregate facts by default. Resolve actual node names locally to per-run aliases when sending data externally; avoid exact positions, identifiers, private endpoint names, credentials, and message bodies. Weather lookup has a separate, explicit location-sharing policy. Do not silently fall back from a configured local/private provider to a cloud endpoint.

## Weather data

Recommend Open-Meteo as the first forecast and historical-weather adapter, with NWS as a separate US forecast/observation/official-alert adapter. Keep weather useful without AI. Preserve each product's provenance rather than blending providers into an unlabeled truth series.

Open-Meteo offers forecast variables and historical reanalysis. Historical forecasts are a different product; its continuous archive stitches early forecast hours, while individual runs preserve the forecast horizon. For an as-of comparison, retain locally acquired forecast snapshots or fetch an identified individual run, rather than using later reanalysis as if it had been known at the time. [Forecast API](https://open-meteo.com/en/docs), [historical weather](https://open-meteo.com/en/docs/historical-weather-api), [historical forecasts](https://open-meteo.com/en/docs/historical-forecast-api)

The NWS API supplies US forecasts, observations, and alerts, with application identification and cache-friendly behavior documented by the service. It is a useful official source, not an assumed global archive. [NWS API](https://www.weather.gov/documentation/services-web-api)

Choose the correct service entitlement and retain attribution. Open-Meteo's free endpoint has non-commercial-use and rate limits; its data license and service entitlement are separate concerns. Recheck terms if deployment or distribution changes. [Open-Meteo terms](https://open-meteo.com/en/terms)

## What weather can explain

Semtech describes rain impact on LoRa as low while noting that it had not performed a specific study. Treat this as context for a cautious hypothesis, not proof that a particular installation cannot degrade during rain. [Semtech LoRa FAQ](https://www.semtech.com/design-support/faq/faq-lora)

Vegetation attenuation and atmospheric refractivity have established propagation references. Temperature, moisture, pressure profiles, obstructions, and path geometry can matter, but a point forecast cannot establish a full-path effect. Do not extrapolate a rain model below its supported frequency range or turn surface humidity alone into a claimed ducting event. [ITU-R P.833](https://www.itu.int/rec/R-REC-P.833/en), [ITU-R P.453](https://www.itu.int/rec/R-REC-P.453/en), [ITU-R P.838](https://www.itu.int/rec/R-REC-P.838/en)

Recommended investigations include coincident signal shifts, wet/seasonal vegetation, wind-related installation changes, and energy availability at known solar-powered nodes. These remain hypotheses until local evidence supports them. Solar irradiance varies with weather and season, making actual charging/battery telemetry relevant to availability analysis. [LoRa Alliance energy-harvesting discussion](https://blog.lora-alliance.org/when-energy-harvesting-is-a-must)

Prioritize source gaps, modem/frequency/power changes, node movement, reporting cadence, network changes, and receiver differences as competing explanations. Packet reception is selective: observed SNR samples describe decoded traffic, not the unobserved failures. No generic weather score, outage probability, or causal conclusion is justified by a chat model alone.

## Research limits

Context7 lookups used `/websites/openrouter_ai`, `/anthropics/anthropic-sdk-python`, and `/websites/developers_openai_api`, followed by current primary documentation and public gateway metadata. The project has no installed provider SDK or existing inference integration to verify. No paid comparison, account-specific privacy check, model tool/schema round trip, local hardware benchmark, real weather join, or propagation calibration has been completed.
