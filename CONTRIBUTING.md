# Contributing to BunnyUI

Use the [documentation index](docs/README.md) to find the feature and contract you want to change. The [Docker installation guide](deploy/README.md#quick-installation) is the quickest way to run the application. The steps below set up the development tools and test fixtures.

## Local development

### Toolchain and setup

Use Linux x86-64 and the versions pinned in [.node-version](.node-version), [.python-version](.python-version), [package.json](package.json), and the [CI workflow](.github/workflows/verify.yml). The full checks also require a local Docker Engine with Compose and the Go version pinned in [publisher/go.mod](publisher/go.mod).

Run from the repository root:

```sh
npm ci --ignore-scripts
uv sync --locked
npx playwright install chromium
```

For frontend development against a local API, follow the [web development guide](apps/web/README.md#development-and-delivery). `npm run dev` serves the compatibility renderer sample on port 4173. Use [an isolated Docker fixture](deploy/README.md#create-and-run-a-fixture) to exercise the compiled app.

### Choose checks for your change

| Check                      | Command                                                                          | Coverage                                                                                                                        |
| -------------------------- | -------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------- |
| Ordinary verification      | `npm run verify`                                                                 | Format, lint, types, boundaries, tests, contracts, schemas, builds, and size budgets                                            |
| Complete foundation gate   | `npm run verify:foundation`                                                      | Ordinary checks with owned PostgreSQL and MQTT fixtures, browser suites, image build, backup and restore, and dependency audits |
| Application UI             | `npm run verify:foundation:browser`                                              | Compiled app and generated client with fictional data                                                                           |
| Compatibility renderer     | `npm run verify:browser`                                                         | Chromium checks of the renderer sample                                                                                          |
| Docker installation        | `./deploy/test_install.sh`, `./deploy/test_button.sh`, and `npm run test:deploy` | Compose configuration and deployment harness tests                                                                              |
| Meshtastic session         | `npm run protocol:client`                                                        | Compatibility against a loopback fake                                                                                           |
| MQTT transport and schemas | `npm run test:mqtt:broker` and `npm run mqtt:schemas:check`                      | Synthetic broker integration and generated schema drift                                                                         |

Ordinary verification reports integration tests it skipped because a fixture was unavailable. The complete gate provisions and removes its fixtures and requires each backend test marked `integration` to run. Mark tests that need the owned database or broker as integration tests. Optional platform tests can report their reason for skipping. The [Verify workflow](.github/workflows/verify.yml) runs the complete gate on pull requests and pushes to `main`.

To run a focused compiled-browser check, name one or more existing specs:

```sh
uv run --locked python scripts/test_foundation_browser.py --test-file commands.spec.ts
```

The runner still creates an isolated fixture and runs setup first. Avoid starting or stopping other Docker fixtures while it runs, because network changes can interrupt Chromium connections. Cover representative desktop and compact layouts, keyboard use, reduced motion, and accessibility for relevant UI changes.

## Module boundaries

Domain models and rules stay independent of HTTP, storage, protocol SDKs, and rendering. Services own use cases and depend on explicit ports. Adapters translate at their boundaries. The app composition wires implementations together.

Plugins use versioned public contracts and declare their capabilities. Configured-source factories and radio binding callbacks stay at module scope so spawned workers can load them. Keep experiment imports out of application code. Run `npm run boundaries` for the dependency checks and `npm run contracts:generate` after changing a supported API.

Read the guide for the area you change:

| Area                                | Reference                                                                                                                                                                              |
| ----------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Backend and workspace               | [Backend structure](backend/README.md) and [workspace API](backend/WORKSPACE.md)                                                                                                       |
| UI and rendering                    | [Web app](apps/web/README.md), [design principles](docs/design/system/principles.md), and [renderer contract](apps/web/src/rendering/README.md)                                        |
| Plugins and transports              | [Plugin contracts](backend/src/bunnyui/ports/plugins.py), [Meshtastic MQTT](backend/MQTT.md), [direct sources](backend/DIRECT.md), and [MeshCore provider](plugins/meshcore/README.md) |
| Sending, identity, and phone access | [Radio commands](backend/COMMANDS.md) and [virtual nodes](backend/VIRTUAL_NODES.md)                                                                                                    |
| Messages and automation             | [Message privacy and delivery](backend/MESSAGES.md) and [rules](backend/RULES.md)                                                                                                      |
| Installation and release            | [Deployment](deploy/README.md) and [container releases](deploy/RELEASING.md)                                                                                                           |

Direct transport tests use loopback gateways, pseudo terminals, and fake GATT clients. Host `dbus-daemon` enables the optional private-bus recovery test. Run the [MeshCore resource measurement](plugins/meshcore/README.md) separately from browser and Docker acceptance workloads.

## User documentation and media

Keep the README focused on what BunnyUI does and how to start it. Put tutorials and task guides in the [user guide](docs/user-guide/README.md). Link to the existing service and deployment references for options and contracts.

Use fictional data in screenshots, clips, and examples. Give screenshots informative alt text, describe what a clip shows nearby, and refresh media when the workflow changes.

## Changes and pull requests

- Explain the problem, resulting behavior, compatibility implications, and relevant checks. Separate unrelated changes.
- Update affected tests, contracts, schemas, docs, and generated clients together. Use regression tests that expose the failure through a supported entry point.
- Explain why new dependencies are needed. Verify compatibility and update the lockfiles through the existing tooling. Preserve upstream notices and generated-code provenance.
- Keep credentials, private keys, personal locations, device settings, message contents, and unsanitized captures out of commits, review inputs, and logs. Get authorization for live deployments, transmissions, and releases.
- State any check you skipped and why. For docs-only changes, verify the instructions, links, and whitespace.

For milestone acceptance, follow the [delivery review and fix gate](docs/plans/2026-12-23-architecture-and-delivery.md#milestone-review-and-fix-gate).
