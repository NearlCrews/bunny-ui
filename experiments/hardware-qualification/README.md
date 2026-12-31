# Check name changes on a physical radio

`owner_name.py` runs the name workflow on one Meshtastic radio over USB. It changes the radio's long name for less than a minute, and the radio announces both names to its mesh. Get the owner's permission for that radio first.

## Before you start

- Close every other connection to the port. `--pause-container` stops one named container for the run and always starts it again.
- Create an owned test database as for the [integration tests](../../CONTRIBUTING.md#choose-checks-for-your-change), and set `BUNNY_UI_TEST_DATABASE_CONFIG`.
- Choose a private directory outside the repository. The baseline can hold channel keys and Wi-Fi credentials.

## Run it

Start with `--read-only`. It saves the baseline and prints the board, firmware, and role without writing to the radio.

```sh
uv run --locked python experiments/hardware-qualification/owner_name.py \
  --port /dev/serial/by-id/usb-EXAMPLE-if00 \
  --expect-name "Fictional Meadow" \
  --private-dir ~/.local/state/bunny-ui-qualification/meadow \
  --read-only
```

The run stops before any write if the radio reports another name, or if its stored owner ID would change with the name. Repeat the command without `--read-only` for the complete check. It renames the radio, confirms the name on the radio, restores the original over a new connection, and compares every settings section with the baseline. If the workflow stops halfway, the script restores the name directly.

A `passed` result qualifies only the printed connection type, board, firmware, and role. Add it to `QUALIFIED_OWNER_RADIOS` and to the [table of tested radios](../../docs/plans/node-management/implementation.md#tested-radios). Never commit the baseline, node ID, or serial number.
