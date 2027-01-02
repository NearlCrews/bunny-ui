# Run BunnyUI with Docker Compose

This guide has the settings and the details of an installation. To try BunnyUI, start with the [quick start](../docs/user-guide/quick-start.md).

You need a regular account on a 64-bit Linux host (x86-64 or ARM64) with Git, access to a local Docker Engine 26 or later, and a [recent Compose plugin](https://docs.docker.com/compose/install/linux/).

## Quick installation

```sh
git clone --depth 1 https://github.com/NearlCrews/bunny-ui.git
cd bunny-ui
./deploy/compose.sh up
```

The installer pulls the published app and publisher images without a registry login, creates private setup files, starts the services, and waits until they are healthy. It prints the address. While there is no owner account, it prints a link that also carries the setup token. The part after `#` stays in the browser. Before the download, it checks Docker, your right to use it, and the port, and says what is missing.

| Command | What it does |
| --- | --- |
| `./deploy/compose.sh up` | Starts BunnyUI. The first start gets the newest release, and later ones keep the installed version |
| `./deploy/compose.sh update` | Gets the newest release and starts it. See [Updates](#updates) |
| `./deploy/compose.sh up --usb` | Lets BunnyUI find radios on USB and in your network. A new installation does this without the option. See [Device access](#device-access) |
| `./deploy/compose.sh up --bluetooth` | The same, with Bluetooth |
| `./deploy/compose.sh up --no-usb` | Turns off the search on USB, in your network, and over Bluetooth |
| `./deploy/compose.sh up --tailscale [NAME]` | Gives BunnyUI an [address in your Tailscale network](#the-address-of-bunnyui-in-tailscale), by default with the name `bunnyui` |
| `./deploy/compose.sh up --phones ADDRESS` | Also lets phones in your home network connect with the Meshtastic app. See [Virtual nodes](#virtual-nodes) |
| `./deploy/compose.sh up --update-button [off]` | Adds or removes the button that starts an update from the page. See [A button for updates](#a-button-for-updates) |
| `./deploy/compose.sh up --build` | Builds and starts this checkout instead of a release |
| `./deploy/compose.sh down` | Stops BunnyUI, and keeps the database and private files |
| `./deploy/compose.sh backup [DIRECTORY]` | Saves the database and its version in a new private directory, by default in your home directory |
| `./deploy/compose.sh restore BACKUP` | Returns to the data and the version in a backup. See [Backups](#backups) |
| `./deploy/compose.sh setup-token` | Shows the setup token again |
| `./deploy/compose.sh ps`, `logs`, `config`, or `exec` | The same as with `docker compose` |

| Variable | Use |
| --- | --- |
| `BUNNY_UI_APP_PORT` | Another port on this computer, if 4180 is taken |
| `BUNNY_UI_IMAGE` | Another image, such as `ghcr.io/nearlcrews/bunny-ui:v0.1.6` to stay on one version |
| `BUNNY_UI_STATE_DIR` | The directory with the secrets and private files. The default is `$XDG_STATE_HOME/bunny-ui`, or `~/.local/state/bunny-ui`. Each directory is a separate installation with its own database |

The installer remembers the ports, the browser origin, the trusted proxies, and the address for phones in the file `settings` of the state directory, after a start that worked. Set a variable to an empty value to forget it. The file `installed` names the version that runs, and `up` stays on that version until you update. Both are plain lists of names and values, and nothing in them is executed.

The app answers only on this computer. For access from others, add [a name in Tailscale](../docs/user-guide/quick-start.md#open-bunnyui-on-your-phone), or set up [HTTPS through a trusted proxy](#https-through-a-trusted-proxy).

### Raspberry Pi

BunnyUI should work on a 64-bit Raspberry Pi 4 or 5 with 4 GB of memory. It has not been tested on one yet, so [tell us how it went](https://github.com/NearlCrews/bunny-ui/issues).

- **System.** Use the 64-bit version of Raspberry Pi OS, and install Docker with [Docker's steps for Debian](https://docs.docker.com/engine/install/debian/). The installer stops on a 32-bit system.
- **Release.** Releases up to v0.1.6 are only for x86-64. Until a newer one is out, `./deploy/compose.sh up --build` builds BunnyUI on the Pi. This can take long.
- **Memory limits.** Raspberry Pi OS turns off the memory limits of containers, and Docker then warns that it ignores them. To turn them on, add `cgroup_enable=memory` to the end of the one line in `/boot/firmware/cmdline.txt`, and restart the Pi.
- **Radios.** BunnyUI finds radios on a USB cable. It does not find a radio board on the GPIO pins.

### Updates

```sh
./deploy/compose.sh update
```

If you have version 0.1.6 or older, run `git pull` once before this. Older installers do not know the command.

The update asks nothing. It changes the files of this folder to those of the new release, and your own changes to other files stay. It has no options, and it stops before any change if something is missing, such as free disk space or a connection to the registry.

- **Your data.** If the new version changes the database, BunnyUI stops, and the update saves a backup in your home directory first.
- **If the new version does not start,** the update returns to the version, the files, and the data from before. What somebody changed in the new version in these minutes is lost. After the radios have started, nothing returns by itself, and the update prints the command that does. To keep what was received since, wait for a newer release that repairs the problem, and run `update` again.
- **If the update is interrupted,** such as by a power failure, run `./deploy/compose.sh up`. It finishes the update, or the return to the version from before. In rare cases, a power failure leaves Docker with a broken container. Then BunnyUI changes nothing, and prints the command that repairs it.
- **If the disk becomes full,** the message says so first, and names the place and the space that is needed. Make room, and then run the command that the message names.
- **If you close the window,** the update goes on. Its messages are in `update.log` in the state directory.

During an update, the state directory also has `update` and, for a change of the database, `update.dump`. The second one is a full copy with text that waits to be sent. Both are removed after the update. If two state directories use this folder, an update of one also changes the files of the other.

For one exact version, use `BUNNY_UI_IMAGE=ghcr.io/nearlcrews/bunny-ui:v0.1.6 ./deploy/compose.sh up`. An older version can only start with data that it knows.

### A button for updates

`./deploy/compose.sh up --update-button` lets an administrator start the same update from **Settings → Updates**. The installer remembers it. It needs systemd for your account, a finished release and not your own build, and lingering, so that an update goes on when you sign out. If something is missing, the option says what, and changes nothing.

The option installs three units for your account. Their names end with the code of this installation:

| Unit | What it does |
| --- | --- |
| `bunny-ui-update-CODE.socket` | Listens on a private socket in the state directory |
| `bunny-ui-update-CODE@.service` | Runs for one connection. It knows one word, and that word starts `update`. Nothing else from the page reaches a command |
| `bunny-ui-finish-CODE.service` | After a restart of the computer, or after the update was killed, runs `up` once if BunnyUI was interrupted while it was stopped, such as in an update. It waits up to one minute for the address of `--phones` |

- **What the app gets:** the directory with the socket and the result of the last update, without the right to write in it. No container gets the Docker socket. Whoever takes over the app or the session of an administrator can start an update to the newest release, at most every 10 minutes, and nothing else.
- **Variables:** the units know only the state directory, the address of Docker, and the remembered settings. If a start has another `BUNNY_UI_` variable, such as `BUNNY_UI_BLUETOOTH_RESERVED_ADDRESSES`, the button is left out, because an update would forget that variable.
- **Messages:** `update.log` in the state directory, and `journalctl --user --unit 'bunny-ui-update-*'`.
- **Remove it:** `up --update-button off` removes the units and their files. `down` does the same, and the next `up` installs them again. If the start with `off` fails, an empty directory `updater` stays until the next start that works, because the old containers need it. Before you delete this folder or the state directory, run one of the two.

### Backups

A backup is a directory with two files: `database.dump` has the data, and `version` names the version that made it. `backup` needs a running BunnyUI. An update and a start that change the database make a backup by themselves. Each one is read completely before it counts. Nothing removes old backups, so delete those that you no longer need.

| Command | What it does |
| --- | --- |
| `./deploy/compose.sh restore DIRECTORY` | Returns to the data and the version |
| `./deploy/compose.sh restore DIRECTORY/database.dump` | Returns to the data, and keeps the installed version |
| `./deploy/compose.sh restore --no-backup BACKUP` | Does not save the present data first. Use this only if the database is damaged |

- **Restore only a file that you made.** A backup can change everything in BunnyUI.
- **Your present data is saved first.** BunnyUI stops for that, so that nothing is missing from it. If the backup fails, or you stop it with Ctrl+C, BunnyUI starts again, and nothing has changed. If the restore stops halfway, BunnyUI stays stopped, and prints the commands that repeat it or return to that data.
- **Afterward,** sign in again and create new API keys. Sending is paused until you turn it on.
- **On another computer,** copy the `secrets/` directory of the state directory there first. Without it, saved passwords and channel keys cannot be opened.
- **A local build** is used again while Docker has its image. Otherwise, the command names the commit to check out.

A restore cannot take back sent messages or changed radio settings. Text that you deleted after the backup comes back, and is removed again at its normal time.

Move backups to protected backup storage. They contain saved message history and omit pending message text, connection status, and radio checks. Store the installation’s `secrets/` directory and configured observation fingerprint key ID separately under restricted access. The runtime spool and the publisher’s Tailscale identity stay on the installation host.

[compose.install.yaml](compose.install.yaml) reuses the service definitions, startup checks, and file secrets in [compose.yaml](compose.yaml). The installation uses a versioned or locally built image for all app roles and keeps the migration as a one-shot job. Validate the combined configuration with `./deploy/compose.sh config --quiet`. [Docker Compose merge](https://docs.docker.com/compose/how-tos/multiple-compose-files/merge/) · [Docker Compose secrets](https://docs.docker.com/compose/how-tos/use-secrets/) · [Docker Compose config](https://docs.docker.com/reference/cli/docker/compose/config/)

## Development and tests

This deployment has PostgreSQL, a one-shot migration job, the HTTP app, a worker, and supervised connectors. Initialization defaults to synthetic observations. A separate empty profile supports configured MQTT and direct Meshtastic observation. These commands create a local development profile, not a production cutover or a physical radio handoff.

To build a development checkout locally, run `./deploy/compose.sh up --build`. See the [container release guide](RELEASING.md) for versioned images.

### Requirements and pins

Use a non-root host account with access to a local Linux Docker Engine 26 or later and Compose with volume subpath support, the pinned repository Python environment, and a Linux AMD64 host, because the MQTT test broker is pinned for it. The harness rejects a remote Docker context or TCP endpoint. Current image versions and immutable digests for AMD64 and ARM64 are recorded in [images.json](images.json):

| Build or service | Version |
| --- | --- |
| Python runtime | 3.14.11, Debian trixie slim |
| Browser build | Node 26.15.1 and npm 12.2.3, Debian bookworm slim |
| Python dependency installer | uv 0.14.0 |
| Database | PostgreSQL 19.0, Debian trixie |
| Publisher build | Go 1.27.5, into an empty image |

Registry metadata was resolved December 23, 2026, and the ARM64 digests on January 1, 2027. [Dockerfile](Dockerfile) uses the locked Python and npm dependencies, builds the production browser files, and copies the virtual environment, backend source, migrations, fixture and protocol plugins, and browser output into one Python runtime image. App, migration, worker, and connector roles use that same image. The Python container deliberately stays below 3.15 for SDK compatibility. It explicitly selects the base image's Python interpreter instead of downloading the developer patch version from `.python-version`.

## Create and run a fixture

Run from the repository root:

```sh
fixture_state=$(uv run --locked python deploy/fixture.py init)
uv run --locked python deploy/fixture.py --state "$fixture_state" config
uv run --locked python deploy/fixture.py --state "$fixture_state" up
```

The app is available at `http://127.0.0.1:4180`. This fixture explicitly allows HTTP on loopback. LAN access and a production HTTPS proxy are outside this recipe. Choose a different loopback port with `--app-port PORT` during initialization if needed.

Initialization creates a unique `bunny-ui-m1-<random>` Compose project and a mode-`0700` state directory beneath `.cache/bunny-ui/deploy/`. The database passwords, one for each [account](../docs/architecture/access-model.md#database-accounts), and the setup token are generated into mode-`0600` files. Nothing prints their values. Supply the setup token from the private `secrets/setup_token` file when claiming the first owner. No default owner password exists.

Compose mounts the files under `/run/secrets`; password and token values are absent from its environment and image. The official PostgreSQL entrypoint reads `POSTGRES_PASSWORD_FILE` internally. Containers run as the launching UID/GID because ordinary Compose file secrets retain the host file owner and mode. Declaring different secret UID/mode settings would silently fail to provide that access. The official PostgreSQL image supplies its own arbitrary-UID initialization support; the recipe adds none.

App roles have read-only roots, all capabilities dropped, no privilege escalation, bounded tmpfs, CPU, memory, process, and log limits, and no host device or socket mounts. The `app` health check probes loopback `/readyz` over HTTP with a bounded timeout and requires HTTP `200`, while `worker` and `connectors` check database schema readiness. The worker also requires a successful processing cycle in the last 90 seconds. It writes the timestamp to its own tmpfs and logs transitions between degraded and recovered processing.

PostgreSQL uses the same restrictions with its own named data volume and writable runtime tmpfs. PostgreSQL 19 data is mounted at `/var/lib/postgresql`, following the image's versioned `PGDATA` layout. The worker measures capacity through an empty read-only subdirectory of the volume. Only PostgreSQL mounts the data directory. See the [Docker volume subpath requirements](https://docs.docker.com/engine/storage/volumes/#mount-a-volume-subdirectory).

Use a dedicated PostgreSQL cluster for each BunnyUI installation. Migration manages fixed cluster-wide role names and their passwords. The fixture provides a separate cluster for each project.

The database network is internal. The app also joins a project-owned web network for loopback publication, to look up a town at Open-Meteo when an administrator asks for it, and to get the list of BunnyUI versions from GitHub. Connectors join it for configured outbound MQTT and TCP connections. The worker stays on the private network. No fixed container name, external network, or global volume is used.

## Empty profile and MQTT

Create a new profile without synthetic nodes before enabling a configured source:

```sh
fixture_state=$(uv run --locked python deploy/fixture.py --empty init)
uv run --locked python deploy/fixture.py --state "$fixture_state" up
```

Claim the owner, open Settings, `Connections`, `Set up by hand`, `Custom MQTT server`, and save the broker, which stays turned off. TLS verification is on by default. `Test the connection` subscribes with a distinct temporary client ID and discards messages. Add authorized channel keys, and turn the connection on when ready. An MQTT observer only subscribes. Sending requires an explicitly enabled, verified command path through a connected physical radio. A dedicated subscribe-only broker account is preferable. Source configuration never imports settings from another application.

Synthetic profiles reject live enablement, rather than mixing fictional nodes into operational evidence. Empty profiles remain empty until enrollment or observations arrive. The [MQTT module contract](../backend/MQTT.md) records APIs, evidence, source limits, and the bounded private spool.

Initialization also generates a public/private sealing-key pair. Only the app receives the public key; only connectors receive the private key. Credential and channel-key values are encrypted before persistence and are never returned by reads. Preserve the private master key separately with protected backups: a database dump alone cannot recover sealed integration secrets. Automatic key rotation is not implemented in this milestone.

Initialization creates a separate random 32-byte `secrets/fingerprint_key`, encoded as base64 in a mode-`0600` file. Only the app mounts this key through `BUNNY_UI_SECRET_FINGERPRINT_KEY_FILE`. It binds submitted credentials and normalized channel keys to retry identities, so exact retries succeed and changed secrets under the same request key return `409`. It grants no secret-opening capability. Preserve it with protected deployment key material; rotating it makes earlier secret-write retry keys conflict safely and requires fresh request keys. Existing development profiles created before this file was introduced need a separately provisioned private fingerprint key before secret writes; do not derive it from another deployment secret.

Initialization also generates independent `secrets/observation_fingerprint_key`
material for connectors, encoded as base64 for 32 random bytes in a private file.
Only connectors mount it through `BUNNY_UI_OBSERVATION_FINGERPRINT_KEY_FILE`;
`BUNNY_UI_OBSERVATION_FINGERPRINT_KEY_ID` defaults to `observation-v1`.
Older profiles need this file provisioned separately before updating Compose.
Missing or invalid material fails closed before collection. Preserve the key and
its ID separately with protected deployment material. Rotation requires a new
key ID and prevents payload matching across the rotation boundary. Existing
unkeyed historical rows, spool entries, and backups are unchanged. The
[collector privacy contract](../backend/MQTT.md) describes those limits.

Forwarded headers are disabled by default. The app health check contacts its own
HTTP readiness endpoint with the configured Host.

### HTTPS through a trusted proxy

The installation defaults to loopback HTTP. For an authorized HTTPS proxy, set
these variables once when calling `./deploy/compose.sh up`. The installer remembers
them. The fixture harness uses its original loopback settings.

| Variable | Value |
| --- | --- |
| `BUNNY_UI_PUBLIC_ORIGIN` | The exact browser origin, such as `https://mesh.example.net`, without a path |
| `BUNNY_UI_ALLOW_INSECURE_HTTP` | The installer sets `false` for an HTTPS origin. Plain HTTP is accepted only for a loopback origin, even when this is `true` |
| `BUNNY_UI_TRUSTED_PROXY_IPS` | `host` for a proxy on this computer. Otherwise, an explicit IP/CIDR allowlist for the address from which the app container sees the proxy |

A proxy on the Docker host usually reaches the container through the gateway
address of the project's `web` network. With `host`, the installer looks up that
one address at each start, because Docker can change it. Do not trust a whole
private range. The proxy terminates TLS, preserves the original `Host`
header, and appends the client address to `X-Forwarded-For`. The app rejects any
other `Host` or browser `Origin`. The published port stays on `127.0.0.1`, so a
proxy on another host needs a separately reviewed network path. The proxy manages the certificates.
Let the proxy close a connection that takes longer than about 15 seconds to send its
headers, for example with `client_header_timeout` in nginx. The app itself closes a request
whose body takes longer than 15 seconds.
Without the installer, use the same Compose options, overlays, and browser origin
for every restart of this profile.

## Local owner recovery

Follow the [offline recovery procedure](../backend/AUTH.md#offline-owner-recovery)
when the owner password is lost or access might be compromised. It replaces the
password and revokes all browser sessions and all API credentials. Run the
fixture command only on a fixture managed at its default loopback origin. For a
separately managed HTTPS profile, run the offline recovery command and restart
the app with that profile's existing Compose definition and HTTPS origin.

```sh
uv run --locked python deploy/fixture.py --state "$fixture_state" recover
```

The connector service has a 1 GiB RAM limit with swap disabled, one CPU, and 64 process slots, with at most five active collectors across MQTT and direct sources, plus two saved MQTT connection checks. Only one pending check is allowed per saved MQTT row. Additional enabled sources report `capacity_wait`; direct sources have no competing check process. A radio that a person adds is checked in a process of its own, at most two at once. The Docker smoke check reads actual cgroup limits. The [mixed resource trials](../docs/implementation/2026-12-23-direct-source-resources.json) preserve three-direct-plus-MQTT and four-direct-plus-MQTT runs. The latest run of four synthetic TCP collectors, one MQTT collector, and two overlapping checks peaked at 647.83 MiB, used no swap, reported no OOM events, and preserved collector generations. All 18 receipts projected, including 14 counted receptions and four cache records; each unchanged periodic radio snapshot was suppressed. All owned containers, networks, and volumes were removed. These are bounded synthetic observations, not physical-device or sustained-throughput guarantees. The earlier [MQTT resource trials](../docs/implementation/2026-12-23-mqtt-source-resources.json) retain failed provisional 512 MiB configurations.

Connectors have a private writable runtime directory for source locks and the metadata spool. Database backups exclude that spool. Its default 512 MiB limit measures serialized normalized records; SQLite allocation, indexes, and journal need additional filesystem headroom. The source inventory reports drops and collection gaps. For detailed retention and disk-pressure maintenance, see the [history and retention guide](../backend/HISTORY.md).

## Device access

The base Compose configuration exposes no hardware and mounts no host D-Bus socket. The search for radios, USB, and Bluetooth need the device access described below. A new installation has all of it except Bluetooth. An installation from before keeps what it had.

### Radios that a person adds in the interface

`compose.radios.yaml` lets BunnyUI [look for radios](../docs/design/features/adding-a-radio.md) and open the one that the person picks. Turn it on for an earlier installation, or for a fixture:

```sh
./deploy/compose.sh up --usb
fixture_state=$(uv run --locked python deploy/fixture.py --empty --radios init)
```

The installer remembers the choice as the directories `finder` and `bluetooth` in the state directory. To turn everything off, run `./deploy/compose.sh up --no-usb`. This removes the finder and the right to open USB ports, also for radios that are already connected, and the file `no-usb` remembers it. `--usb` turns USB and the network on again.

| Part | What it gets |
| --- | --- |
| Finder, a container of its own | The network of the host, a read-only view of `/dev` without any right to a device, and one directory that it shares with the app. No secret, database, or published port. Its user ID is 65534, and not yours. With Bluetooth it is yours, because the host decides by the user who may use Bluetooth. See [what it could reach](../docs/architecture/access-model.md) |
| Connectors | The same view of `/dev`, and two device rules, 166 and 188, which are the USB serial ports `ttyACM` and `ttyUSB` |
| App | The directory with the socket of the finder |

- **Group.** `BUNNY_UI_SERIAL_GID` is the numeric group that may use serial ports. The installer and the fixture CLI find `dialout` or `uucp`. With neither, it uses the group of the user, and USB radios then stay closed.
- **View of `/dev`.** It is the whole directory, because a radio can be plugged in later. The file systems that are mounted inside it stay out, so the containers do not see the terminals or the shared memory of the host. This needs Docker Engine 25 or newer.
- **Tunnel device.** Docker lets every container open `/dev/net/tun`, and a rule cannot take that away. No service has the right to administer a network, so opening it creates nothing.
- **Console and terminals.** Docker also permits the devices 5:0, 5:1, 5:2, and 136. The open terminals are not in the view, and the first and third lead a container only to terminals of its own. The console, 5:1, is in the view. Its file belongs to root and nobody else may use it, so never run a service as root.
- **Network search.** It sends one multicast question to the local network, when an administrator opens **Add a connection** or searches again. It contacts no radio.
- **Bluetooth.** `compose.bluetooth.yaml` and `compose.radios-bluetooth.yaml` add it. The installer selects them with `--bluetooth`, and needs BlueZ on the host. The fixture CLI does not select these two.

`npm run test:foundation:docker` checks these limits in a container with the same rules and its own device files, and checks that the services have no access to the console. It opens no device of the computer.

### One fixed device, Bluetooth, and virtual nodes

An empty profile can also save direct serial, Bluetooth, or TCP sources through `Connections`, `Set up by hand` and the `/api/v1/direct/sources` API. That form saves new sources disabled, and the API defaults `enabled` to false. Saving does not open, scan, or pair. Set the explicit expected native identity before enabling the saved revision. TCP uses a configured private LAN or Tailscale host and port, defaulting to 4403. A direct source opens no port of its own. A [virtual node](#virtual-nodes) is a separate setting that starts turned off. See the [direct adapter contract](../backend/DIRECT.md).

These optional files describe explicit deployment changes:

| Example | Required configuration and effect |
| --- | --- |
| [compose.serial.yaml](compose.serial.yaml) | `BUNNY_UI_SERIAL_DEVICE` selects one persistent host device path; `BUNNY_UI_SERIAL_GID` supplies its numeric device group. The file maps it to `/dev/bunny-ui-radio` and sets the runtime allowlist `BUNNY_UI_SERIAL_DEVICES` to that container path. The saved source endpoint must match that path. |
| [compose.bluetooth.yaml](compose.bluetooth.yaml) | Sets `BUNNY_UI_BLUETOOTH_ENABLED=true` and mounts `/run/dbus/system_bus_socket`. The policy of the host must allow the user of the container to use BlueZ. The guided steps pair a radio. For a source from `Connections`, `Set up by hand`, pair it before. The saved source selects one explicit address. Existing connections are refused by default. An optional, initially empty `BUNNY_UI_BLUETOOTH_RESERVED_ADDRESSES` allowlist grants sole operational use and bounded connection recovery for exact paired addresses; other applications must not use those devices. See the [ownership policy](../backend/DIRECT.md#device-access-and-ownership). |
| [compose.virtual-node.yaml](compose.virtual-node.yaml) | Adds the `phones` container, which forwards one virtual-node port to the connectors. It publishes that port on `BUNNY_UI_VIRTUAL_NODE_HOST_ADDRESS`, which is `127.0.0.1` unless it is set. `BUNNY_UI_VIRTUAL_NODE_PORT` is the port on both sides, 4403 unless it is set. See [Virtual nodes](#virtual-nodes). |

The socket's read-only bind flag protects its mount path, not D-Bus method calls.
The connector can call methods allowed by host policy for its authenticated UID;
the mount does not enforce read-only RPC access or a BlueZ-only sandbox.

These files are deployment examples, not overlays selected by the fixture CLI. `fixture.py` passes `compose.yaml`, `compose.test.yaml` for test profiles, and the files of `--publisher` and `--radios`. It has no flag for the files in this table and does not forward arbitrary host-shell runtime variables. Setting those variables in the shell alone therefore does not add device access. Applying either example requires a separately managed Compose invocation with the initialized profile's project, UID/GID, private files, runtime directory, and the appropriate overlay. A supported physical-device startup recipe is not provided by this harness yet. Do not substitute an unrelated existing Compose project.

Enabling a direct source starts a bounded local configuration handshake. The expected identity, firmware, and fresh matching completion must verify before it reports `connected`. Another correlated local configuration probe runs 60 seconds after verification, with a default 90-second response deadline. A live TCP listener with a dead Bluetooth backend does not satisfy that probe. Quiet read timeouts alone do not establish failure; `Connection settings` exposes verification and failure timestamps separately from transport counters and LoRa evidence. These are observation-only local reads, not RF commands.

Moving an installed radio is a separate, explicitly authorized physical handoff with identity verification, a protected configuration backup, exclusive ownership, and a return procedure. Initializing a profile or running the synthetic measurements does not perform that handoff or contact an installed radio, gateway, or monitoring service.

## Virtual nodes

A virtual node lets Meshtastic apps share one direct radio through BunnyUI. The [virtual-node contract](../docs/architecture/virtual-node.md) defines what an app can read and send. A virtual node is off until an administrator turns it on under `Phone app` in Settings, and then the connectors role opens its TCP port on loopback.

For phones in your home network, give the installer the address of this computer in that network:

```sh
./deploy/compose.sh up --phones 192.168.1.20
```

Without an address, the command suggests one. The installer remembers it, and `up --phones off` ends it. It accepts only a private IPv4 address that this computer has. `BUNNY_UI_VIRTUAL_NODE_PORT` chooses another port than 4403. Only one port is open, so one radio at a time can be used this way. [Names in Tailscale](#names-in-tailscale) with a token do not have this limit.

Give this computer a fixed address in the settings of your router. If the address changes, phones cannot connect until you run `up --phones` with the new one. Everything else keeps working meanwhile, also after a restart of the computer, and during an update or a restore.

Two settings of the connectors role name the other addresses of this computer that an administrator can choose under `Phone app`. Neither opens a port by itself:

| Variable | Address |
| --- | --- |
| `BUNNY_UI_VIRTUAL_NODE_LAN_ADDRESS` | One IP address of this computer on the local network |
| `BUNNY_UI_VIRTUAL_NODE_TAILNET_ADDRESS` | One IP address of this computer on the tailnet |

Meshtastic apps connect without a password, and the TCP protocol is not encrypted. Every device that reaches the port can read the radio's messages and send as the radio. Limit access with the host firewall or the tailnet rules, and never forward the port from the internet.

In a container, loopback is the connectors container itself, so no app outside it can connect. `compose.virtual-node.yaml` opens the container side for each virtual node that has `Local network` selected, and publishes the port on one host address. That host address, not the choice under `Phone app`, then decides who can connect. `Phone app` shows that address, and for connected apps the address of the `phones` container. Without `BUNNY_UI_VIRTUAL_NODE_HOST_ADDRESS`, it shows the address that the browser used for BunnyUI.

## The address of BunnyUI in Tailscale

`./deploy/compose.sh up --tailscale` does the same as **Settings → Other devices**, for a computer without a screen. It starts BunnyUI, prints a link to approve it in Tailscale, and waits for up to 30 minutes. Then it prints the address. While there is no owner account, the address carries the setup token, so keep it private.

- BunnyUI runs while the command waits, and continues after Ctrl+C. Other commands of the installer can run meanwhile. The same command continues later.
- The command ends with an error if the address does not work yet. BunnyUI then still runs.
- It also turns on the publisher in an older installation. Names of radios that are already turned on then [start as well](#names-in-tailscale). If the installed version is too old for the address, the command changes nothing and asks for an update first.
- It works only together with the approval, so it is no option for a script that runs without a person.

The [guide to the name](../backend/WEB_NAME.md) has the details.

## Names in Tailscale

For your own devices, one radio can use the [name of the web page](../backend/WEB_NAME.md#the-port-for-the-meshtastic-app), without a tag or a token. The rest of this part is about a name of its own for each radio.

Before adding the first name, define `tag:bunnyui` in the tailnet policy, allow the intended clients to reach that tag on TCP port 4403, and save a Tailscale API access token under **Settings → Phone app**. Each allowed client can use the radio connection without a separate password. Published names keep working if you remove the saved token. Adding a new name requires a valid token.

Fresh Docker installations start the publisher alongside the app. Adding a radio under **Connections** starts collection. To make that radio reachable from a phone on your tailnet, turn on its phone connection under **Settings → Phone app**, then choose **Add Tailscale name**. Enter your own short device name, such as `ridge`. When the status shows **Published**, use the displayed MagicDNS address and TCP port 4403 in the Meshtastic app.

**Upgrading an older installation:** Review the names already turned on in **Settings → Phone app**. Starting the publisher will try to register those names. To enable it, [update](#updates) BunnyUI and run the following with your installation’s usual state directory, port, and HTTPS settings:

```sh
BUNNY_UI_ENABLE_PUBLISHER=true ./deploy/compose.sh up
```

The installer remembers this choice. Later starts include the publisher automatically. For a custom registry, the installer appends `-publisher` to the app image repository and uses the same tag, or the version in the label of an installed image. Set `BUNNY_UI_PUBLISHER_IMAGE` explicitly if your images use different names or an image that you pin by digest has no version label.

The [publication guide](../backend/PUBLICATIONS.md) explains the states and token. Development fixtures opt in when created:

```sh
fixture_state=$(uv run --locked python deploy/fixture.py --empty --publisher init)
```

| Variable | Service | Directory |
| --- | --- | --- |
| `BUNNY_UI_PUBLISHER_DIR` | Connectors and publisher | The sockets that both share. On the host, it is the parent of `sockets/`, `state/`, and `web/` |
| `BUNNY_UI_PUBLISHER_STATE_DIR` | Publisher | The private keys of the devices. No other service mounts it |
| `BUNNY_UI_WEB_DIR` | App | The socket for browsers that use the [name of the web page](../backend/WEB_NAME.md) |
| `BUNNY_UI_PUBLISHER_PAGE` | Publisher | The same socket, which it can use and not replace |

These directories are private to the user that runs the containers. The publisher has an outbound network of its own, 512 MB of memory, and no published port, secret, or database. It sends no logs to Tailscale.

A backup does not contain the state directory. To move the publisher, use its `pack` and `unpack` commands, and never run two copies. After a restore, look in Tailscale for devices with the tag `tag:bunnyui` that `Phone app` does not show, and delete them there.

## Real PostgreSQL integration tests

The explicit test override adds an ephemeral database port bound only to `127.0.0.1`, plus a separate project-owned access network. Normal fixture mode publishes no database port. The app receives an available temporary loopback port in test mode:

```sh
fixture_state=$(uv run --locked python deploy/fixture.py --test init)
uv run --locked python deploy/fixture.py --state "$fixture_state" database-up
BUNNY_UI_TEST_DATABASE_CONFIG="$fixture_state/connection.json" \
  uv run --locked pytest backend/tests/data
```

`connection.json` contains a fixture marker, project, host, port, database name, user, and password-file path. It contains no password or DSN. Tests read the secret file inside the fixture and create isolated schemas. Do not replace this file with production connection information.

On a shared host, coordinate builds and integration runs through the project lock:

```sh
flock /tmp/bunny-ui-m1/heavy.lock \
  uv run --locked python deploy/fixture.py --state "$fixture_state" database-up
```

Use the external lock to coordinate `up`, the full smoke test, and database suites on a shared host. Image builds, database dumps, restore steps, and migrations each have a 30-minute subprocess limit. The harness and Compose allow the connectors 35 seconds to finish shutdown.

## Backup, restore, and cleanup

The fixture restore command restarts the default loopback profile. A separately managed HTTPS installation requires its own Compose definition and origin.

Use these commands to back up and restore a loopback fixture. The custom-format dump lives outside its database volume.

```sh
fixture_backup=$(uv run --locked python deploy/fixture.py --state "$fixture_state" backup)
uv run --locked python deploy/fixture.py --state "$fixture_state" --backup "$fixture_backup" restore
```

Backups and their checksum manifests remain private within the selected fixture's `backups/` directory. A successful backup syncs both files and the directory before returning the archive path. Dump failures leave details in a private log printed by the command. The archive captures the application's `public` schema and omits transient work. Restore rejects another project's archive or a changed checksum before touching services. It builds a missing runtime image and starts and verifies PostgreSQL before marking a restore pending. A failed build leaves the database and startup alone. Restore then durably records a private `restore-pending.json` marker, stops app, worker, and connectors, restores in one database transaction, migrates the restored schema, and runs the application's `restored` command. Only after migration and finalization succeed does it remove the marker and start the roles. Finalization changes the event epoch, revokes restored access, and leaves transmissions paused. Down migrations are not used.

Archive preparation and database replacement are separate steps. `pg_restore` first writes the verified archive's SQL to a private, unlinked temporary file without connecting to the database. The file starts with explicit `BEGIN` and the schema replacement. Only after archive preparation succeeds does the harness append `COMMIT` and a fresh completion acknowledgement query. `psql --set=ON_ERROR_STOP=1 --no-psqlrc --tuples-only --no-align` executes that prepared script. The fixture replaces its `public` schema, including partitioned tables. Other schemas in that database must be independent of `public`, since PostgreSQL also drops objects that depend on the replaced schema. A preparation failure leaves the database untouched. A SQL error or stream cutoff before the final `COMMIT` rolls the replacement back, preserving the previous schema and data. The temporary SQL file is removed when the restore attempt exits.

Success requires both exit code zero and the exact completion acknowledgement output after `COMMIT`. A clean exit on early EOF is insufficient. Missing acknowledgement keeps recovery pending, including the conservative case where the commit succeeded but the acknowledgement was lost. The random acknowledgement and captured SQL output are not printed. Retry the verified archive through the normal guarded recovery flow.

Migration and application finalization follow the archive transaction as separate steps. They are protected by the pending marker, so a failure after the archive commits still prevents application startup. The marker does not claim that every recovery step shares one transaction.

If restore, migration, or finalization fails or is interrupted, the pending marker remains and `up` refuses to start application roles. Retry the same restore command with a verified backup from that fixture. The retry builds a missing image and starts PostgreSQL if needed. To build it separately, use the `build` action, which also works while a restore is pending. The retry reapplies the archive and completes migration and finalization before starting services. Keep the marker in place until that recovery succeeds. Its file and containing directory are private, and its atomic write and directory entry are synced before the database changes.

A private per-fixture file lock makes startup, shutdown, database startup, backup, restore, and owner recovery mutually exclusive. Backup also refuses to run while `restore-pending.json` is present. A second operation fails immediately rather than starting roles or dumping data during an active restore. Process exit releases the lock; the durable pending marker continues to block startup and backup after an interrupted restore.

Stop the selected fixture while keeping its database:

```sh
uv run --locked python deploy/fixture.py --state "$fixture_state" down
```

Remove that fixture's containers, networks, named volume, and verified owned `bunny-ui-fixture:<project>` image tag (when no owned services still reference it):

```sh
uv run --locked python deploy/fixture.py --state "$fixture_state" --volumes down
```

Private state, secret files, and backups remain on disk for review. Delete only that selected cache directory when no longer needed. The harness never removes base image IDs, runs a global Docker prune, or acts on an arbitrary Compose project.

## Bounded smoke and safety checks

The full smoke creates a fresh test project, builds its runtime image, claims the owner, signs in, waits for projected fixture nodes, backs up the database, changes watched-node metadata, restores, checks both the recovered projection and new event epoch, and then runs the owner recovery command. Its cleanup removes that test project's volumes and containers even on a failed check, and after Ctrl-C or a termination signal. The cleanup can take a few minutes, and a second signal does not stop it:

```sh
uv run --locked python deploy/fixture.py test
```

The command refuses `--state`, because its cleanup deletes the database. It never uses an existing fixture.

This command requires the completed foundation code and is separate from the fast, Docker-free safety suite:

```sh
uv run --locked python -m unittest deploy.test_fixture
```

The unit suite checks private file permissions, excluded host database and application settings, local-engine selection, project ownership, partial-backup cleanup, foreign-archive rejection, durable restore guards, archive preparation failure, transaction executor failure, clean EOF at transaction statement boundaries, exact completion acknowledgement, interrupted and failed finalization, startup refusal, migration order, and successful retry. Actual database, migration, HTTP, and browser results are recorded in the milestone result after integration.

Verified December 23, 2026, on Linux AMD64: pinned multi-stage image build, the full Docker smoke described above, 19 Docker-free safety tests, Ruff lint/format, and strict Pyright. The smoke recovered the backed-up projection, changed the event epoch, kept transmissions paused, and left no containers or volumes belonging to its test project. A separately owned fixture database remained available for the other integration suites. Browser behavior has its own acceptance checks.

A separate real PostgreSQL fault injection verified archive rollback: a synthetic table created after the backup survived an appended `SELECT 1/0` failure inside the restore transaction. `psql` returned exit code 3, application roles stayed stopped, and the pending marker blocked ordinary startup. Retrying the unmodified backup removed the post-backup table, cleared the marker, and restarted the roles. The test verified fixture ownership before changing data and removed only that project's containers and volumes afterward.

A further database-only EOF drill cut the prepared script after its complete archive and before its explicit `COMMIT`. Real `psql` exited zero, the post-backup sentinel survived rollback, and the harness rejected the missing completion acknowledgement while preserving the private pending marker and blocking startup. Retrying the intact archive committed, acknowledged completion, and removed the sentinel. This narrower drill did not run migrations or application finalization; its marker intentionally stayed pending until fixture cleanup. Only its newly owned database containers and volumes were removed.

## Primary references

- [Docker Compose file secrets](https://docs.docker.com/reference/compose-file/secrets/).
- [Compose service configuration](https://docs.docker.com/reference/compose-file/services/).
- [Docker container networking](https://docs.docker.com/engine/network/).
- [PostgreSQL official image source](https://github.com/docker-library/postgres).
- [PostgreSQL `psql` transaction and error behavior](https://www.postgresql.org/docs/19/app-psql.html).
- [uv Docker integration](https://docs.astral.sh/uv/guides/integration/docker/).
- [Node official image source](https://github.com/nodejs/docker-node).

Image tags explain provenance; the Dockerfiles and the Compose service use immutable digests of multi-platform images, verified against official registry metadata. `deploy/test_start.sh --build` builds a checkout, starts it, checks it, and removes its containers and data.
