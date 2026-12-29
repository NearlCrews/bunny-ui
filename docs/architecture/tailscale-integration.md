# Native Tailscale integration

Status: native named virtual-node access is a confirmed requirement, December 23, 2026. The owner explicitly permits replacing existing tools and forwarding layers to achieve a better outcome. Milestone 5c compared two candidates on the owner's tailnet on December 25, 2026, and selected **one embedded `tsnet` device for each name**. The [publication guide](../../backend/PUBLICATIONS.md) describes what is implemented, and the M5c brief records the comparison. The text about other candidates below explains the choice, and describes no plan. Research and the current configuration review record the evidence. This plan does not authorize a production cutover.

## User-facing contract

The owner can publish each compatible virtual node under a stable friendly name and connect from an authorized Meshtastic client using that name on TCP port 4403. Examples of the intended names are `hilltop-base`, `pine-ridge`, `mill-relay`, and `lake-station`. Show the actual complete tailnet DNS name and port in BunnyUI, with copy actions and independently timestamped verification results. The short label works only where the caller's MagicDNS resolution supports it.

Treat the display name, protocol-native node identity, virtual-node ID, publication ID, provider resource ID, endpoint label, and full DNS name as separate values. Renaming the radio does not silently rename a network endpoint. A friendly name never changes which physical/native node the service represents without an explicit rebind review.

The phone always connects to BunnyUI. A stable publication binds a logical virtual-node target, not a USB device path, Bluetooth address, or raw upstream socket. BunnyUI selects and recovers an authorized route without requiring phone-side transport configuration. Route and gateway changes preserve the target binding, permissions, and command evidence. LoRa-only targets such as the remote radio require the separately tested [remote-access session profile](virtual-node.md#lora-only-remote-access); naming and transport abstraction do not establish missing protocol capabilities.

This feature publishes a virtual-node session service. It does not install Tailscale on a radio, expose every overheard node, or grant arbitrary commands to MQTT-only nodes. Enrollment over MQTT remains useful without a virtual-node endpoint. MeshCore has separate protocol capabilities; do not expose a repeater CLI as a Meshtastic node.

## Candidate architectures and selection

### Selection limits

The provider spike is bounded so that it cannot delay unrelated work. The [virtual-node session server](virtual-node.md) is the same for every candidate, so nothing before publication depends on this choice.

- Milestone 0 proves only the provider interface, using a simulated provider with two named fixture endpoints.
- The real spike is the first task of milestone 5c, after the owner authorizes tailnet changes.
- Prototype two candidates: **A**, a small Go `tsnet` publisher with one identity for each virtual node, and **B**, named Services advertised by one dedicated and tagged `tailscaled`. Per-node official identities with Serve are the fallback if neither passes. Consider the daemon/network integration only if all three fail.
- Test in this order: two names on port 4403 reach the correct node from the actual phone app, state survives a restart, and drain and rename work. Stop testing a candidate at its first failure.
- If both pass, choose the one with fewer manual steps for each new node.

### Background and candidates

Start with a BunnyUI-owned Meshtastic session server that implements the required client framing, identity/configuration replay, session lifecycle, and coordinated command behavior. Its listener can attach directly to a suitable network provider. It need not sit behind socat, reuse a bridge container, or proxy an existing MeshMonitor endpoint. Internal TCP forwarding is an implementation option, not a requirement.

These are the candidates that the selection limits narrow:

| Candidate | Question to resolve |
| --- | --- |
| Native session handling with embedded Tailscale listeners | Can direct accepted connections deliver stable per-node names, reliable sessions, and useful peer identity with fewer operational layers? Evaluate tsnet and its language/runtime cost as a first-class option. |
| Native session handling with Tailscale named Services | Do service-specific addresses and a supported managed host give the best lifecycle, migration, and maintenance outcome? A forwarding step is acceptable only when its benefits justify it. |
| Native session handling with a supported daemon/network integration | Can ordinary listeners and scoped daemon management meet naming, isolation, and observability requirements cleanly? Prove the actual container routing and DNS behavior. |
| Per-node official Tailscale identities with Serve | Retain as a comparison baseline for client compatibility and operational cost, not as the default because the existing stack resembles it. |

Named Services remains a researched candidate with native service addressing and TCP support. It is not a prerequisite for considering embedding. [Official Services documentation](https://tailscale.com/docs/features/tailscale-services)

```mermaid
flowchart LR
    C[Authorized Meshtastic clients] --> Q[hilltop-base named endpoint, TCP 4403]
    C --> D[pine-ridge named endpoint, TCP 4403]
    Q --> T[Selected Tailscale network provider]
    D --> T
    T --> V1[Native gateway virtual-node sessions]
    T --> V2[Native secondary radio virtual-node sessions]
    V1 --> A[Shared command arbitration and source ownership]
    V2 --> A
    A --> R[Single owner of each physical source]
    P[Publication API and controller] --> T
    P --> S[(Desired state, binding, and operation history)]
```

Listener placement follows the selected architecture: embedded accepted connections can enter native session handling directly; a daemon/Service candidate may use private listeners with explicit bindings. There is no requirement for a host-published port per radio, a per-radio relay container, or host-wide Docker control. Prove connection handoff and reachability in the spike. If a candidate uses an internal TCP target, do not pretend another container is `localhost`.

Keep Tailscale behind a publication/network-provider boundary. LAN-only operation, collection, history, and automation continue when it is disabled. The proposed Python backend does not preclude a focused Go tsnet component or a revised process boundary when that improves the outcome. Compare the full build, deployment, lifecycle, and failure surface instead of rejecting a candidate because another language is involved. Official embedding supports independent nodes and TCP listeners. [tsnet server API](https://tailscale.com/docs/reference/tsnet-server-api)

Selection requires demonstrated named access and mobile compatibility, correct node identity/replay, source ownership and command arbitration, peer/access semantics, restart/reconnect behavior, bounded buffering/backpressure, observability, resource use, and name migration/rollback. Record latency and resource measurements, manual setup steps, failure recovery, and maintenance implications. Favor the simplest design that satisfies those outcomes; do not force a forwarding hop or remove a useful one for appearance alone.

## Ownership and lifecycle

The integration owns persistent private network state and explicitly scoped management authority. Depending on the selected provider, this may be an embedded instance or a dedicated daemon with the identity/tag policy it requires. Do not share or copy live state from existing per-node containers. The application API process does not need host D-Bus, the Docker socket, physical radio access, or unrestricted control of the host's Tailscale daemon. Provider-specific management stays behind its supported interface.

Define a publication-provider contract for inspect capabilities, validate binding, prepare/publish, inspect status, drain, unpublish, and reconcile owned resources. Inputs contain stable IDs and an authorized binding to a native virtual node, not an arbitrary proxy URL. An internal target address is needed only by a provider that forwards to another listener. Output separates desired revision, provider resource ID, stage evidence, errors, and observed times. All changes are durable operations with idempotency keys and revision conflict detection. A stale controller generation cannot modify a newer binding.

For a named-Services implementation, support two provisioning modes:

- Externally managed: an administrator defines and approves the named service. BunnyUI configures only its local owned advertisement and reports external setup requirements. Ordinary operation needs no tailnet-wide administrative API credential.
- Application managed: an explicitly configured integration credential can manage the allowed service resources through documented APIs. Validate actual available scopes at implementation time; never infer that enrollment credentials also grant service management or policy editing. General tailnet policy administration is outside this feature.

The control API offers service operations and documented permission scopes. Use those contracts rather than browser automation. Keep credential values write-only and out of responses, URLs, logs, fixtures, and design artifacts. [Tailscale API](https://tailscale.com/api#tag/services)

Reconcile only resources whose provider IDs and ownership records belong to this deployment. A name match alone does not authorize adoption or deletion. A provider using Serve must not reset unrelated Serve configuration. On partial failure, retain an actionable operation record and reconcile toward the last committed revision. Startup and ordinary status polling must not create duplicate identities or resources. Explicitly distinguish disabling local advertisement from deleting a tailnet definition. [Serve reference](https://tailscale.com/docs/reference/tailscale-cli/serve)

## State and access semantics

Represent these independent axes:

| Axis | Examples |
| --- | --- |
| Integration | Disabled, enrollment required, authenticated, expired, degraded, unavailable. |
| Definition and binding | Missing, valid, name conflict, identity mismatch, revision conflict. |
| Publication | Not published, configuring, advertised, awaiting approval, active, draining, error. |
| Backend | Listener ready, unavailable, replay only, source reconnecting, unsupported operation. |
| Verification | Not checked, DNS resolved from a named client, TCP connected, protocol identity verified, failed, outdated. |
| Sessions | Client count, start time, negotiated compatibility, bounded replay, and observable command attempts. |

An advertised service can have an unavailable backend. A successful local TCP test does not prove remote DNS, policy access, mobile compatibility, or an RF response. Store verification scope, caller/probe location, time, and result. Use passive state inspection during normal reconciliation. Any active protocol probe must be explicitly scoped, have session limits, and avoid RF transmission.

Tailnet grants restrict which callers can reach each TCP endpoint. The Meshtastic TCP protocol has no client sign-in, so every tailnet peer that the policy permits can use the endpoint. The [virtual-node access policy](virtual-node.md#access-policy) therefore denies administration by default and removes secrets from the configuration replay. Do not label an endpoint read-only unless every supported request is actually constrained. Keep virtual-client commands inside the same capabilities, source ownership, durable attempt recording, and transmission pacing as API and rule commands. Never transparently relay a write request around the coordinator.

TCP forwarding hides the original client address unless the provider passes it on. Tailscale can send a PROXY protocol header for TCP, and `tsnet` can identify a connected peer. Do not infer a user identity from a runtime's shared address or invent per-user attribution. Every candidate must demonstrate its peer/access semantics. If peer-aware permissions are required, prove supported authenticated connection identity or metadata end to end and reject candidates that cannot meet it. Do not insert a PROXY header into a Meshtastic stream unless the virtual-node listener deliberately understands it. The application HTTP/API account model remains independent of tailnet reachability.

## Inbound publication and outbound sources

Keep named inbound publication separate from connecting BunnyUI to a remote TCP source over Tailscale. An outbound source stores its verified DNS name/port and uses the configured connector network path. A service address cannot act as that connector's outbound identity. Do not assume Docker containers inherit the host's MagicDNS resolver or Tailscale routes.

The spike must prove actual DNS and TCP access from the connector container. Choose an explicitly documented host-routed or dedicated Tailscale client networking profile if needed, with only the access that profile requires. Do not claim that an ordinary protocol SDK automatically supports a userspace SOCKS proxy. No SDK or network profile is selected before that compatibility evidence exists.

## API and interface

Expose versioned application APIs for integration configuration/capabilities, virtual-node publications, name/binding validation, desired versus observed status, publish/drain/unpublish, verification requests/results, sessions, and operation history. Publish live status events through the existing resumable event contract. UI and external clients use these same interfaces. Separate read and configuration permissions; endpoint publication does not imply source-admin permission.

The [screen contract](../design/system/workflows.md) places publication in source Virtual node details and integration settings. Reuse endpoint rows, capability rows, notices, progress stages, dialogs, and copy controls. Do not create another bespoke dashboard. Expose full name, port, bound native identity, readiness axes, and last verification rather than a single online badge.

## Name migration and rollback

1. Inventory existing provider identities, DNS names, grants, mobile clients, virtual-node mappings, and actual supported versions without changing them. Confirm each source identity before any later hardware handoff.
2. Build and test temporary publication names such as `ht-hilltop-base` against deterministic virtual-node fixtures. Verify name/address isolation, restart persistence, replay, concurrent sessions, and no RF side effects.
3. Rehearse with real authorized clients under an approved integration window. Use only radios that BunnyUI already owns. Every other radio stays in the current deployment until its own authorized handoff. Never open a second direct connection to a radio for this test.
4. Plan the exact transition from existing device names to the selected provider's identities or service names. Preflight namespace conflicts. Reusing `hilltop-base` can require renaming or retiring its existing tailnet identity. Do not promise a DNS alias can preserve a duplicate name or that a replacement inherits an old device's IP.
5. At cutover, drain sessions, hand off each physical source once, change the agreed publication binding/name, verify full DNS and protocol identity, then reconnect clients. DNS caching and reconnect behavior mean zero downtime is not guaranteed.
6. Retain protected rollback state and a documented reverse name/binding procedure. Restore the former owner and publication if verification fails. Remove obsolete tailnet resources only after acceptance and an explicit retirement decision.

Do not publish two active backends for the same physical-node service as an informal failover mechanism. Stateful configuration replay and source leases require one authoritative owner. Tailscale routing flexibility does not supply that application-level guarantee.

## Required exit evidence

- Resolve and connect by name on the actual intended mobile/desktop clients; verify the selected provider's prerequisites and account availability without assuming a plan entitlement.
- Two named endpoints both use port 4403 and return their own correct fixture identities/configuration. Wrong names, duplicate labels, and identity mismatches fail clearly.
- Restart preserves the runtime identity and owned service bindings; crash recovery and concurrent operations do not duplicate publication or source ownership.
- Pending approval, revoked enrollment, denied grants, expired credentials, missing backend, runtime outage, and external resource deletion produce accurate UI/API states.
- The selected connection path preserves Meshtastic framing, reconnects, bounded replay, backpressure, and concurrent session behavior. Direct listeners and forwarded connections use the same native session contract. No unrequested RF transmission occurs.
- Permission checks and command arbitration apply to every supported virtual-client write; unknown/unsupported requests have explicit compatibility behavior.
- A client on a published endpoint cannot obtain the private key, administration keys, or Wi-Fi or MQTT passwords, and configuration writes are refused under the default policy.
- Drain/rename/rollback is rehearsed with temporary names, and private state backup/restore has a documented, tested single-owner procedure.

The publication acceptance used fictional radios. Plan and rehearse each physical handoff independently.
