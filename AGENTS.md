# BunnyUI repository instructions

Read [CONTRIBUTING.md](CONTRIBUTING.md) for toolchain setup, checks, and pull requests. Use the [documentation index](docs/README.md) to find the contract for your change. The [delivery plan](docs/plans/2026-12-23-architecture-and-delivery.md) defines milestone scope and acceptance.

## Product and contracts

- BunnyUI is a standalone application. Keep collection, runtime operation, and tests independent of MeshMonitor, its virtual nodes, and its database.
- Keep observation and control separate. Preserve protocol and network identity, observation provenance, freshness, and uncertainty. Distinguish direct receptions, reported neighbors, traceroute hops, and inferred links.
- Use the same documented API for the web interface and external clients. Preserve supported protocol behavior and saved-data compatibility. Regenerate contracts and generated clients through the repository scripts.
- Read the contracts for [observations](docs/architecture/unified-observation-model.md), [radio commands](docs/architecture/radio-commands.md), [virtual nodes](docs/architecture/virtual-node.md), [access and privacy](docs/architecture/access-model.md), [runtime and operations](docs/architecture/runtime-and-operations.md), and [Tailscale publication](docs/architecture/tailscale-integration.md) as applicable.
- Transmissions use a verified, authorized physical sender and the existing command queue. Treat an MQTT publish as transport evidence and require separate evidence of radio execution.
- Follow the [mesh analysis contract](docs/architecture/mesh-analysis.md) for provider calls, evidence, and privacy. Keep model-generated rules as inactive drafts until they pass the normal preview and activation flow.

## Implementation

- Keep protocol adapters, domain rules, application services, storage, and presentation behind their documented interfaces. Plugins use versioned public contracts and declared capabilities.
- Reuse existing modules and UI primitives. Keep related tests and docs with changes to public APIs, behavior, or configuration.
- Verify dependencies against maintained primary sources and preserve reproducible dependency and container pins.
- Read the [design principles](docs/design/system/principles.md) before changing visible behavior or copy. Use shared design tokens and follow the [extension rules](docs/design/system/extensions.md) for new features.
- Use American English, Oxford commas, and no em dashes in committed prose.

## Verification

- Run the applicable [contributor checks](CONTRIBUTING.md#choose-checks-for-your-change) with fictional or sanitized fixtures. Include a regression for a behavioral defect when existing coverage misses it.
- Check layout, interaction, and WebGL changes in a real browser. Cover keyboard interaction, responsive layout, reduced motion, and accessibility as applicable.
- Record actual results and skipped checks. Use the complete foundation gate for milestone acceptance.

## Operational boundaries

- Planning does not authorize changing running services, opening competing radio connections, or transmitting over the mesh.
- Use isolated fixtures for development and review. Verify physical radio identity before any authorized hardware maintenance.
- Keep credentials, private keys, message contents, precise locations, and unsanitized captures out of source control, screenshots, and logs. Use fictional data for examples and review snapshots.
- Obtain authorization before deployments, release tags, image or package publication, or production data export.

## Milestone review checkpoint

Use the [delivery review gate](docs/plans/2026-12-23-architecture-and-delivery.md#milestone-review-and-fix-gate) for review scopes, acceptance evidence, and closeout. Reviewers receive sanitized snapshots. Keep required reviews and unresolved defects visible in the milestone record.
