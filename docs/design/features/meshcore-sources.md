# MeshCore observation sources

## Task and workspace

Add a MeshCore companion or repeater to Sources, then inspect its observations in the existing unified map, topology, nodes, and traffic views. Preserve filters, selection, evidence, and time context. This extends source setup and inventory; it does not add a separate dashboard or navigation item.

## Scope and service contract

Companion sources use serial, TCP, or an explicitly paired Bluetooth endpoint. Packet-logging repeaters and stock status-only repeaters use a supported local CLI transport. Setup records the expected full public key and a MeshCore logical network. The administrator saves a disabled source, arranges exclusive ownership, and explicitly enables collection. The supported source API uses the existing permission, revision, idempotency, and queued receipt rules. A saved receipt does not prove a radio is connected.

Full public keys remain distinct from Meshtastic node numbers and short path references. Preserve protocol, network, physical receiver, transport, timestamps, decode state, and authenticity. An unresolved path is not a measured link. Missing signal values display as unknown. Status-only operation does not claim traffic coverage. Companion capture limits and repeater logs without signal measurements remain visible.

## Components and states

Reuse the page of a connection, the form frame, network selector, field primitives, buttons, notices, and facts. Use existing semantic tokens and modular styles. Full keys wrap without forcing horizontal page scrolling. The form explains what each kind of radio can hear before the save. It does not offer RF commands, time changes, message queue reads, channel secret reads, discovery, pairing, or firmware maintenance. `New MeshCore radio` stands under `Connections`, `Set up by hand`.

Loading, disabled collection, verification pending, limited capture, status only, disconnected, and permission-denied states retain distinct wording. Source data remains separate from unsaved form drafts. Background refresh does not overwrite a draft or announce every packet. A network failure or ambiguous server error freezes the submitted source, body, and request key. `Save again` sends that exact save, and `Cancel` drops it and reads the current state. A save names the revision that the form opened with, whatever a background refresh brings. Network creation is also locked while a save is uncertain. Known validation failures allow correction when no earlier save is uncertain. A rejected retry does not resolve the original uncertain outcome; a revision conflict requires a fresh revision, which `Show the current settings` loads. Collection enablement rechecks administrator permission and current capabilities in the service.

The received-record counter includes local reports and cached records. The separate `traffic_received` counter identifies observed traffic; status records do not establish packet logging. Transport failure, identity mismatch, and missing collector heartbeats take priority over logging explanations. Exact permission denial clears privileged source data and stops its polling, with focus returned to the heading of the page when its previous control disappears. Unrelated request-origin errors retain the current editor. Access resumes after a fresh permission confirmation.

## Interaction and acceptance

Use native labeled controls, inline validation, and first-invalid-field focus. Leaving the form returns focus to the page of the connection. Keep all workflows keyboard accessible, preserve drafts through reauthentication, and verify 320 CSS-pixel reflow, enlarged text, reduced motion, and accessible names in a compiled browser. Catalog examples include a long key, companion partial coverage, a healthy status-only repeater, unobserved and invalid packet logs, and disconnected transport. All examples and screenshot inputs are fictional.

Unit and browser fixtures cover disabled-first saves, protocol-specific network selection, invalid keys, mode/transport combinations, clear status-only labeling, unknown signal values, permissions, revision errors, focus, and compact layout. Mixed-protocol API and workspace fixtures prove that both receptions survive cross-source matching and that cached status does not inflate traffic. Implementation and measured acceptance are recorded separately from this design reference.

The [compiled desktop and compact references](../2026-12-24-meshcore-sources/README.md) show the catalog, editor, and inventory states before milestone 6a, using fictional data. The M3c result records verification, review status, and operational limits.
