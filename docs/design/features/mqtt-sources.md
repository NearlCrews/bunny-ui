# MQTT sources and collected node data

Prepared December 23, 2026. This feature follows the [extension contract](../system/extensions.md) and reuses the shared dark tokens, fields, buttons, notices, and disclosures. It adds observation access through MQTT without adding another mesh dashboard or implying radio control.

## Source inventory and setup

`Connections` lists MQTT servers among all connections and labels synthetic sources. The page of a server starts with its state, the switch, the server address, whether the connection is encrypted, and when something last arrived. Received, decoded, and opaque deliveries, drops, and the exact settings are in its advanced section. Received deliveries include repeats and retained messages; they are not the deduplicated packet count shown in Traffic.

Only an administrator can load connection settings or change them. An observer sees collection state without privileged configuration requests or unavailable administrative controls. `Change settings` is a page of its own. Opening, canceling, or saving it moves focus predictably, and saving never turns collection on.

New sources save disabled. The form has a mesh, which is chosen already, the server, and the sign-in, and it defaults to certificate- and hostname-verified TLS. Topic filters and limits are in the advanced section. Turning encryption off shows a warning beside the choice, and that choice is the consent that the service asks for. Moving a source explains that existing observations stay in the old network and only future observations use the new one. Synthetic replay cannot enable live collection; the resulting conflict explains that an empty live profile is required.

## Write-only replacement

Configured status is separate from the replacement field. Broker credentials and channel keys are never retrieved into form fields, URLs, browser storage, screenshots, or status responses. The fields for a new sign-in are empty, and leaving them empty keeps the saved one. Submitting an attempt clears the values and the replacement selection, including after failure. When the service refuses a request that had a sign-in, the next save needs the sign-in again, or the choice to save without one. After an uncertain outcome, `Save again` repeats exactly the same request, and the form keeps the values in memory only for that. After a revision conflict, the present settings are loaded before another save. This prevents an empty retry from accidentally replacing an existing credential.

`Channel passwords` is a page of its own, for each mesh group. The Meshtastic app calls such a password the key, or PSK, and the page says so. It accepts a write-only base64 key and an explicit AES-CTR or AES-CCM mode. A saved channel displays that it has a password, and its mode when that is not the usual one. Editing retains the originally loaded revision so a concurrent update cannot silently overwrite it. The isolated catalog contains a local field-clearing example; it does not contact an API or broker.

## Checks and enrollment

`Test the connection` checks the server's captured saved revision with a separate client ID. It is available for a disabled source. A result identifies its revision and distinguishes queued, succeeded, failed, expired, and superseded states. Success verifies connection and subscription only. It does not verify radio reachability, command support, or actual collection. The interface polls only that bounded job, and drops a result that belongs to earlier settings. It creates no second event stream.

`Watch a radio` accepts a Meshtastic native identity such as `!1a2b3c4d` in the selected source's network. The accepted receipt says enrollment is queued until the projector makes the watched node visible. It invents neither a position nor a command path. Nodes with matching native identities in different networks remain distinct.

## On the page of a radio

Collected node data is labeled as latest metadata, independent of the selected traffic window. Native identity claims remain unverified; telemetry values retain their units, source, and receipt time when known. Retained or cached deliveries preserve their class, and unknown measurement age is explicit rather than inferred from broker delivery time. Missing metadata and missing telemetry have explicit empty states. Reading this section does not request radio telemetry.

Position selection states why an operator override, retained finer fix, latest report, or no eligible position was chosen. Automatic reports with reduced precision show their precision in bits, even when a radius in meters is unavailable. Their age stays distinct from node activity. The latest automatic report remains inspectable while an override is active.

An administrator can queue a display-only position override or its removal. The receipt remains queued until a newer authoritative workspace confirms the requested state. A bounded wait ends with an honest unconfirmed status and refresh, allowing recovery from superseded changes. Overrides apply from now and do not change historical views. They never configure a radio or create link evidence.

## Lifecycle and acceptance

The existing shared snapshot cursor refreshes inventory and selected-node reads. Requests abort on disposal or scope changes; late responses cannot replace a newer scope. Secrets are cleared on editor teardown. Connection-check timers and position-confirmation timers stop when their owner is removed. There is no feature-owned event stream.

Compiled-browser acceptance uses an isolated loopback deployment and fictional credentials. It exercises disabled setup, a plaintext warning, write-only channel replacement, a failed connection check, watched-node enrollment, fixture activation refusal, concurrent revision conflicts, read-only presentation, and projected position changes. Source inventory is checked with automated accessibility rules and at 320px, including long names. This evidence covers those authored states; it does not establish operational broker, MeshCore, serial, Bluetooth, Tailscale, radio command, or screen-reader conformance.

A separate [synthetic MQTT browser runner](../../../scripts/test_mqtt_browser.py) starts an empty compiled profile and an owned local broker. Its [browser case](../../../tests/mqtt-browser/mqtt.spec.ts) saves credentials through the interface, verifies a successful saved connection while disabled, enables subscription, and publishes fictional node and coarse-position reports. The already-open directory updates through the real collector, projector, API, and shared event stream. It checks cursor advancement, one shared worker, position provenance, and the precision label in history. This proves the authored local integration, not access to an operational gateway or its credentials. Run it with `uv run --locked python scripts/test_mqtt_browser.py`; it cleans up its own application, broker, and collector processes.
