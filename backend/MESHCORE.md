# MeshCore observation contract

M3c is implemented and verified with isolated fixtures. The milestone result records verification, resource measurements, and physical acceptance limits.

Companion, packet-logging repeater, and stock status-only repeater are distinct configured modes. Sources save disabled and require an explicit endpoint, expected full public key, and MeshCore logical network. The administrator arranges exclusive access before enabling collection. Native host serial permissions and Bluetooth policy are shared with the Meshtastic adapter.

The source API uses the existing administrator permission, UUID idempotency key, saved revision, queued receipt, and health rules. MeshCore settings use `/api/v1/meshcore/sources`, with list, create, and revision-checked update operations. A receipt confirms queued work, not radio verification. The UI uses that same API.

Companions use supported serial, TCP, or previously paired Bluetooth access. Passive startup reads local device information, local identity, and the contact catalog. It does not consume message queues, set time, advertise, change configuration, read private keys or channel secrets, or submit RF commands. Repeaters use exact local CLI queries, and packet logging is observed only if its firmware already emits the supported format. The application does not enable logging, flash firmware, or infer a traffic stream from status-only operation.

Full public keys and Meshtastic node numbers remain distinct. Raw bodies and successful plaintext decoding are excluded from observation storage and events. Source receive logs can have incomplete capture coverage, and repeater raw lines can lack signal fields. Unknown metrics remain unknown. Short path references remain ambiguous and do not establish measured links. A local CLI reply without a nonce has weaker correlation than a Meshtastic configuration completion; health must not claim equivalence.

The additive versioned metadata boundary preserves old Meshtastic observations, IDs, receipts, privacy-key boundaries, and spool replay. Both protocols use the same fenced ingestion, projection, queries, coverage, and statistics services. See the [design record](../docs/design/features/meshcore-sources.md), [research inputs](../docs/research/2026-12-23-meshcore-implementation.md), and milestone preparation.

Source health separates all received records from `traffic_received`. Startup and transport discards retain counted source-only gaps even when radio verification fails; no unverified packet enters node or link projection. Shared advertisements count as receptions without refreshing the original sender or replacing live metadata. Contact catalog completeness and malformed logging remain visible independently of transport availability.
