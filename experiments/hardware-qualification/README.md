# Check setting changes on a physical radio

These checks run one setting's workflow on one Meshtastic radio over USB, and restore the original value. Get the owner's permission for that radio and that setting first.

| Check | What it does to the radio |
| --- | --- |
| `owner_name.py` | Changes the long name for less than a minute. The radio announces both names to its mesh. |
| `display_timeout.py` | Changes how long the display stays on to 45 seconds, and back. The radio restarts after each change and hears nothing meanwhile. |

## Before you start

- Close every other connection to the port. `--pause-container` stops one named container for the run and always starts it again.
- Create an owned test database as for the [integration tests](../../CONTRIBUTING.md#choose-checks-for-your-change), and set `BUNNY_UI_TEST_DATABASE_CONFIG`.
- Choose a private directory outside the repository. The baseline can hold channel keys and Wi-Fi credentials.

## Run it

Start with `--read-only`. It saves the baseline and prints the board, firmware, and role without writing to the radio. Both checks take the same options.

```sh
uv run --locked python experiments/hardware-qualification/owner_name.py \
  --port /dev/serial/by-id/usb-EXAMPLE-if00 \
  --expect-name "Fictional Meadow" \
  --private-dir ~/.local/state/bunny-ui-qualification/meadow \
  --read-only
```

The run stops before any write if the radio reports another name, or if its stored owner ID would change with the name. Repeat the command without `--read-only` for the complete check. It renames the radio, confirms the name on the radio, restores the original over a new connection, and compares every settings section with the baseline. If the workflow stops halfway, the script restores the name directly.

The display check follows the same order. It also requires the radio to restart after each change, and confirms the timeout over the next connection. Watch the screen during the run to confirm that it turns off after 45 seconds, because the radio reports only the saved value.

A `passed` result qualifies only the printed connection type, board, firmware, and role. Add a name result to `QUALIFIED_OWNER_RADIOS`, or a display result to `QUALIFIED_DISPLAY_RADIOS` with the duration that its firmware uses for a zero, and to the [table of tested radios](../../docs/plans/node-management/implementation.md#tested-radios). Never commit the baseline, node ID, or serial number.
