# Feature extension contract

Every new core or plugin feature uses this contract and the [design principles](principles.md). The goal is a product that grows without becoming harder to use: a new feature must not add a main place, a color, or a longer first screen.

## Choose the smallest suitable home

| Capability | Default extension point |
| --- | --- |
| Another way to connect | One more choice in the guided `Add a connection`, and its state in Connections. |
| Another node or link measurement | The advanced section on the page of a radio, or a column in the expert view of links. |
| Another time-series statistic | The expert view of traffic, with units and coverage. |
| Another rule action or condition | The full rule editor with its validation, preview, and history. It becomes a choice in `Make your own` only if most people would use it. |
| Another remote-access provider | A guided setup in `Sharing and access`. |
| Another analysis tool, model provider, or weather product | Ask mesh typed tools and evidence compositions, integration settings, and existing diagnostics/traffic charts. No new AI palette or independent control path. |
| Another messaging operation | Existing conversation or command detail with capability checks. |
| Another administration capability | The advanced section of Settings, with permissions and operation evidence. |
| A genuinely new frequent task | A main place needs the owner's decision, after a test shows that people cannot find the task in the four that exist. |

## Feature design record

Before implementation, add a focused record under `docs/design/features/` using the template below. A small feature can fill it in a few paragraphs. Do not require a new generated image when existing components fully describe the change.

Start with the [screen check](principles.md#screen-check) for each screen, then add:

```text
Feature and user task:
Parent workspace and extension point:
Protocol/network/source scope:
Public API, permission, and capability requirements:
Identity, direction, units, time, and provenance semantics:
Shared components and tokens reused:
New primitive or token, if necessary, and why reuse is insufficient:
Normal flow and resulting behavior:
Loading, empty, filtered empty, partial, stale, unavailable, denied, and error states:
Guided setup, its steps, and what is filled in without asking:
New settings, their defaults, and why a person has to choose:
Side effects, command evidence, retry/idempotency, and confirmation behavior:
Keyboard, screen-reader, touch, reduced-motion, and compact-layout behavior:
Deterministic fixtures and acceptance checks:
Catalog stories/screenshots and unresolved limits:
```

## Plugin UI contract

First-party features follow the same public contracts proposed for plugins. A manifest registers a stable feature ID, compatible contract version, extension slot, label, icon key, required permissions, capability predicate, data schema/API, and configuration schema. IDs are namespaced; human labels are not identifiers. Registration order must not determine privilege or presentation priority.

Core owns navigation, selection, filters, time context, tokens, primitives, dialogs, notifications, loading/error behavior, and API clients. Plugins contribute supported data and components through registered slots. They cannot inject arbitrary global CSS, mutate unrelated workspace state, talk directly to radio SDKs, or read database tables. Follow the same lifecycle and renderer cleanup rules as core features.

An unavailable optional provider shows a concise explanation and setup link where relevant. Wrap each extension slot in an isolated framework render error boundary (such as Svelte 5 `<svelte:boundary>`) that attributes the failure to the plugin ID, offers `Reload panel`, and contains exceptions without breaking the map or other panels. An operation that disappears after a capability change cannot remain callable through a stale UI; the service also rechecks authorization and capability at execution time. Manifest permissions describe intent. They do not contain hostile code, because a panel runs with the full authority of the session. Untrusted third-party code requires an explicit isolation/trust design before support is claimed.

## Acceptance gate

- Pass the [screen check](principles.md#screen-check), and have someone who has not seen the feature complete its task.
- Reuse or deliberately extend tokens and component contracts; record new roles rather than copying a nearby color or dimension.
- Add component-catalog examples for the feature's meaningful states, including permission and capability failures. Use deterministic synthetic data and frozen clocks for stable visual checks.
- Verify desktop and compact compositions, long names/IDs, enlarged text, keyboard-only completion, focus restoration, reduced motion, and structured canvas alternatives.
- Check real rendered contrast, control targets, and accessible names. Automated checks supplement manual interaction checks.
- Preserve evidence direction, missing values, counts, provenance, and time semantics. Test those behaviors where they can mislead or cause side effects.
- Verify the supported API, permissions, schema drift, and retry behavior. Keep layout state out of domain services and domain logic out of presentation components.
- Run the repository's actual formatter, lint, type, boundary, test, build, and browser checks once those commands exist. Update reference docs and intended visual snapshots with the change.

Review snapshots for intent; never accept every changed screenshot automatically. Keep the catalog independent of live radios, production brokers, and Tailscale enrollment. A fixture publication action simulates the provider instead of editing a real tailnet.

## Reference maintenance

Treat visual direction approval, specification, implementation, and verification as separate statuses. A semantic token or shared primitive change gets a migration note covering affected features and catalog cases. Prefer additive changes; remove deprecated aliases only after consumers migrate. Update this reference in the same change as any behavior that intentionally deviates from it.

The catalog should cover Button, Field, Filter, Panel, Sheet, Advanced section, Setup step, Connection notice, Node identity, Directional link, Signal chart, Capability row, Command progress, Endpoint row, Rule outcome, Retention summary, Map marker and cluster, Basemap states, Node detail, Traceroute result, Message composer, Sign-in, Attention item, and all documented failure states. Choose catalog tooling during the compatibility spike; a specific framework integration is not assumed installed.

The [Ask mesh feature](../features/mesh-analysis.md) adds scoped analysis progress, findings, evidence citations, and data-sharing/usage disclosure to that catalog. Its model responses use deterministic mocked provider fixtures for UI verification.
