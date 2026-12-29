# First-party fixture adapter

`bunnyui_fixture.FixtureAdapter` is a trusted, restart-loaded adapter for public contract version 1. It publishes three fictional identities, three observation-only sources, and one directed neighbor report. It has no devices, network clients, database handle, or production configuration.

The manifest declares identity, semantic version, compatible contract version, capabilities, permissions, lifecycle, and a JSON configuration schema. The foundation accepts explicitly registered factories with the supported empty configuration. Registration rejects unknown IDs, duplicate IDs, incompatible contracts, unknown capabilities, ungranted permissions, and unsupported lifecycle/configuration shapes before starting an adapter.

`start(sink)` receives only `ObservationWorkPort`. `collect()` submits a deterministic work identity, so restarts do not replace watched metadata or append duplicate initial events. `stop()` releases the lifecycle reference. The runtime composition root owns the concrete registry; the generic loader never imports this implementation.

Use `bunnyui.domain` and `bunnyui.ports` for new first-party adapters. Do not import storage, API, or runtime internals. Contract changes must include compatibility tests, source capability behavior, API coverage, and lifecycle/error handling. A manifest describes trusted code and does not sandbox it. Third-party installation and hot reload are outside this foundation.
