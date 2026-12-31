# Check setting changes on a physical radio

These checks run one setting's workflow on a radio over USB, and restore the original value. Get the owner's permission for that radio and that setting first.

| Check | What it does to the radio |
| --- | --- |
| `owner_name` | Changes the long name for less than a minute. The radio announces both names to its mesh. |
| `display_timeout` | Changes how long the display stays on to 45 seconds, and back. The radio restarts after each change and hears nothing meanwhile. |
| `modem_preset` | Moves the radio to Medium Fast for less than a minute, and back. The radio leaves its mesh meanwhile. |
| `restart` | Restarts the radio once. It hears nothing meanwhile. |
| `remote_name` | Changes the long name of a second radio over the mesh, and back. That radio restarts after each change. If the radios use different presets or slots, it leaves its mesh for the length of the run. |
| `meshcore_name` | Reads the name of a MeshCore repeater. It changes nothing. |

## Before you start

- Close every other connection to the port. `--pause-container` stops one named container for the run and always starts it again. Repeat it for another container.
- Create an owned test database as for the [integration tests](../../CONTRIBUTING.md#choose-checks-for-your-change), and set `BUNNY_UI_TEST_DATABASE_CONFIG`.
- Choose a private directory outside the repository. The baseline can hold channel keys and Wi-Fi credentials.

## Run it

Start with `--read-only`. It saves the baseline and prints the board, firmware, and role without writing to the radio. The Meshtastic checks take the same options. `meshcore_name` takes only `--port`, `--pause-container`, and `--read-only`, and keeps no baseline.

```sh
uv run --locked python experiments/hardware-qualification owner_name \
  --port /dev/serial/by-id/usb-EXAMPLE-if00 \
  --expect-name "Fictional Meadow" \
  --private-dir ~/.local/state/bunny-ui-qualification/meadow \
  --read-only
```

The run stops before any write if the radio reports another name, or if its stored owner ID would change with the name. Repeat the command without `--read-only` for the complete check. It renames the radio, confirms the name on the radio, restores the original over a new connection, and compares every settings section with the baseline. If the workflow stops halfway, the script restores the name directly.

The display check follows the same order. It also requires the radio to restart after each change, and confirms the timeout over the next connection. Watch the screen during the run to confirm that it turns off after 45 seconds, because the radio reports only the saved value.

The preset check needs a radio with a preset that BunnyUI offers, and stops before any write on another one. It also compares the counted starts to confirm that the radio did not restart. A board that restarts whenever its port opens therefore fails this check. Use `--temporary-preset` if the radio already has Medium Fast. The restart check has nothing to restore, so it only compares the radio with the baseline.

The check over the mesh needs two radios on USB: the sender under `--port`, and the target under `--target-port`, `--target-expect-name`, and `--target-private-dir`. The target must list the sender's key as an administrator, and both must share a channel. The target sends the sender a short packet on that channel, because BunnyUI offers a remote name only after the sender heard the target by radio. BunnyUI also accepts no answer that arrived through MQTT. If both radios use MQTT, `--target-mqtt-off` turns it off on the target for the run. The target takes the sender's preset and frequency slot for the run. Afterward, the script restores everything over USB, including the name if that is still necessary.

The repeater check compares the name from BunnyUI with a direct reading, and confirms that a change is refused.

A `passed` result qualifies only the printed connection type, board, firmware, and role. Add it to the part of `TESTED_RADIOS` for that setting, a display result with the duration that its firmware uses for a zero, and to the [table of tested radios](../../docs/plans/node-management/implementation.md#tested-radios). Never commit the baseline, node ID, or serial number.
