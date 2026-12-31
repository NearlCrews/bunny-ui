# Isolated Meshtastic firmware simulator

This milestone 0 experiment runs the actual upstream Linux firmware in simulated-radio mode. It is independent of the application decoder, the fake radio, MeshMonitor, and every physical radio. It does not transmit RF or send a message command.

## Tested route

The tested firmware is `v2.8.3.65961e2`, source commit `65961e2cd524f1746e855357c1991a9d3f639892`. The official `meshtastic/meshtasticd:2.8.3.65961e2-alpha` image is pinned to its Linux AMD64 manifest digest in [pins.json](pins.json), alongside the Python 3.14.11 capture image. The mutable tags are provenance only. The launcher uses digests and refuses to pull implicitly.

With Docker Engine available and Python 3.14:

```sh
python experiments/firmware-simulator/run.py pull
python experiments/firmware-simulator/run.py capture
```

On a shared development host, schedule those operations with other builds:

```sh
mkdir -p /tmp/bunny-ui-m0
flock /tmp/bunny-ui-m0/heavy.lock python experiments/firmware-simulator/run.py pull
flock /tmp/bunny-ui-m0/heavy.lock python experiments/firmware-simulator/run.py capture
```

The output is a fresh private directory beneath `.cache/bunny-ui/firmware-simulator/captures/`. A completed run creates `normal`, `config-only`, and `nodes-only` captures. Each has:

- `.bin`: original `94 c3`, length, and `FromRadio` bytes through the matching configuration completion.
- `.request.bin`: the exact `ToRadio.want_config_id` request, with framing.
- `.json`: nonce, pinned image/source provenance, firmware-reported version when present, SHA-256, and per-frame offset, length, receive time, and variant name.

Raw captures and logs stay out of version control. Even a simulated radio can produce private configuration material. The directory is mode `0700`, and files are mode `0600`. Sanitized fixtures belong with the [protocol spike](../protocol/), after its sanitizer and assertions pass.

## Verify a local radio name change

With the pinned container images present, run:

```sh
uv run --locked python experiments/firmware-simulator/run.py owner-name
```

This exercises BunnyUI's local Meshtastic name exchange against the actual upstream Linux firmware without transmitting RF. The client uses the locked protobuf runtime and the same encoder and response checks as the direct collector. It checks the firmware version, board, and device role from the local configuration handshake, reads the owner, renames the simulated radio, reads the result, and restores the original name. It then compares the complete owner record with its baseline.

A fresh simulator can retain an old ID in its owner record after adopting a new node number. In this case the test first verifies that the editor refuses the rename. The fixture then explicitly normalizes the disposable radio's stored ID to establish the second test case. The application performs no such normalization. The same container isolation and private log policy apply to both cases.

## Verify a display timeout change

```sh
uv run --locked python experiments/firmware-simulator/run.py display-timeout
```

The firmware saves a changed display timeout and restarts. The run reads the complete display section, checks that a stale edit is refused, and changes the timeout to 45 seconds, to zero, and back to its original value. After each change it waits for the restart, connects again, and compares the complete section with the one that it sent. The simulated radio has no display, so the run says nothing about when a screen turns off.

## Verify a remote name change

```sh
uv run --locked python experiments/firmware-simulator/run.py remote-name
```

This run starts two simulated radios. The test program carries each simulated transmission from one radio to the other, encrypted as the firmware sent it. It connects to the first radio and asks for the second radio's name. The second radio refuses, because it does not list the first radio's key. The fixture then adds that key over the second radio's own connection. After that, the run reads the name, changes it, checks that a stale edit is refused, and restores the original owner record.

The `--sim` switch turns off public key encryption in this firmware, so these two radios start without it. The synthetic configuration still selects the simulated radio module.

## Verify settings that can cut off access

```sh
uv run --locked python experiments/firmware-simulator/run.py access-settings
```

The run changes the modem preset to Medium Fast and back, and compares the complete LoRa section each time. A stale edit is refused. The radio stays connected for longer than the firmware's delay before a restart, so the preset needs none. The run then asks for a restart, waits for it, and connects to the same radio again. This build does not count its starts. BunnyUI therefore offers no restart for it, and the check after the restart reports that nothing proved it.

## Isolation and lifetime

`run.py` starts one disposable firmware container with `--sim`, or two containers without it for the remote name. Each has an explicit [synthetic config](simulator.yaml), an authored hardware identifier, and fresh temporary state. The upstream `--sim` switch forces the simulated driver before hardware initialization, and the synthetic config selects the same driver. Explicit configuration avoids host configuration discovery, disables BLE and UDP, and contains no serial, GPS, or device paths.

The firmware has `--network none`, so only loopback exists in its network namespace. A separate Python container joins that same namespace and connects exclusively to `127.0.0.1:4403`. A second radio joins it too and listens on port 4404. No host ports are published. There is no host networking, device passthrough, Docker socket mount, host configuration mount, or external broker route. The firmware's internal TCP listener can bind all interfaces because the only available interface is isolated loopback.

All containers run as the invoking UID/GID with read-only roots, all capabilities dropped, no privilege escalation, 64 process limits, one CPU, and 256 MiB memory limits. Firmware state lives in bounded tmpfs mounts. The collector sees only this recipe and its new output directory. The only requests it can construct are three configuration nonces. Each handshake has a 30-second and 1 MiB limit. The outer collector command has a 105-second limit, with cleanup on success or failure. Container logs rotate at 1 MiB.

Containers receive unique names and the label `org.bunnyui.experiment=firmware-simulator`. Normal cleanup removes all of them and anonymous volumes. If the orchestration process is forcibly killed, inspect only that label and remove the matching experiment containers. Do not stop unrelated containers:

```sh
docker ps -a --filter label=org.bunnyui.experiment=firmware-simulator
docker rm --force --volumes <specific-experiment-container-name>
```

## Independently expected behavior

[expected-handshake.json](expected-handshake.json) was authored from immutable `PhoneAPI.cpp` and the pinned protobuf field numbers, then checked against the actual simulator output. It is an expected manifest, not a captured transcript. Config and module sections advance by numeric tag, rather than the textual order of switch cases.

The normal nonce is `305419896`; the special configuration-only and nodes-only nonces are `69420` and `69421`. Configuration-only still sends the local node in its preamble. Nodes-only emits node records and the echoed completion without configuration or a file manifest. Heartbeat queue status can interleave with the state machine, although this collector sends no heartbeats.

The collector's independent, standard-library wire inspector validates framing, the expected nonce, and the reported firmware version. It does not import BunnyUI protocol code or the Meshtastic SDK. Decoder-side validation must still verify the nested messages and replay semantics.

## Verification on December 23, 2026

The digest-pinned official image was pulled and run successfully on this Linux AMD64 host in the isolation described above. The normal handshake reported firmware `2.8.3.65961e2`. Initial captures contained:

| Scenario | Frames | Raw bytes | Evidence |
| --- | ---: | ---: | --- |
| Normal | 46 | 1,130 | Eight channels, ten config sections, seventeen module sections, five file entries, and the echoed nonce |
| Configuration only | 46 | 1,128 | Same sections, with the own-node record retained |
| Nodes only | 2 | 106 | One own-node record and the echoed nonce |

The real captures confirmed that the empty `config.device_ui` section is emitted and `moduleConfig.ambient_lighting` precedes `detection_sensor`. These are now part of the expected manifest. Ruff formatting, Ruff lint, and strict Pyright passed for the recipe scripts. A post-run Docker listing showed no remaining experiment containers.

A second run with firmware-version validation enabled also passed: 46, 46, and 2 frames. Its normal and configuration-only streams were 1,135 and 1,133 bytes. Runtime-generated values and temporary file state can change byte lengths, so frame structure and decoded expectations are the contract, rather than those illustrative byte counts.

These captures contain one newly initialized synthetic node. They do not establish other-node replay, post-handshake cache classification, multi-client delivery, physical transport behavior, or mobile-client compatibility. Those require separate fixtures and acceptance tests. Fresh-state firmware logs include missing preference-file messages; no existing preference files were mounted or reused.

## Optional source build

The normal route uses the upstream built image so it does not require a compiler download or long firmware build. To obtain the immutable source and try an isolated source build:

```sh
python experiments/firmware-simulator/fetch-source.py
python experiments/firmware-simulator/build-source.py
```

`fetch-source.py` creates a new cache checkout, verifies its full commit, and initializes the submodule commits recorded by that commit. It refuses to reuse an existing directory. `Dockerfile.source` builds the native environment with PlatformIO `6.1.19`, two compile jobs, a pinned Python base image, and a fixed Debian archive snapshot. It exports the binary and dependency inventories into `.cache/bunny-ui/firmware-simulator/source-build/`. It does not install packages on the host or start the resulting binary.

The source-build route has not been run. It is not yet a completely locked or byte-reproducible build: PlatformIO's transitive Python dependencies and every upstream library archive need an artifact lock. The recorded native-platform and framework commits are immutable; the official image digest pins all runtime build outputs for the tested route. A custom binary needs separate provenance and capture validation before replacing that pin.

## Primary references

- [Firmware source at the pinned commit](https://github.com/meshtastic/firmware/tree/65961e2cd524f1746e855357c1991a9d3f639892).
- [Simulator flags and early hardware-init return](https://github.com/meshtastic/firmware/blob/65961e2cd524f1746e855357c1991a9d3f639892/src/platform/portduino/PortduinoGlue.cpp).
- [Firmware configuration state machine](https://github.com/meshtastic/firmware/blob/65961e2cd524f1746e855357c1991a9d3f639892/src/mesh/PhoneAPI.cpp).
- [Upstream simulator test](https://github.com/meshtastic/firmware/blob/65961e2cd524f1746e855357c1991a9d3f639892/bin/test-simulator.sh).
- [Native environment and pinned platform](https://github.com/meshtastic/firmware/blob/65961e2cd524f1746e855357c1991a9d3f639892/variants/native/portduino.ini).
- [Official container tagging workflow](https://github.com/meshtastic/firmware/blob/65961e2cd524f1746e855357c1991a9d3f639892/.github/workflows/docker_manifest.yml).
- [Docker network namespace sharing](https://docs.docker.com/engine/network/).

Context7 was consulted for the firmware and Docker APIs first. Its firmware entry had no indexed 2.8.3 documentation, so immutable upstream source and registry metadata were used for version-specific facts. Registry pins were resolved December 23, 2026.
