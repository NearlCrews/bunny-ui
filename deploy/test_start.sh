#!/usr/bin/env bash
# Start a new installation with the installer, check it, and remove its containers and data.
# The options are those of "compose.sh up". Without --build, BUNNY_UI_IMAGE names the image.
set -euo pipefail

installer=$(dirname -- "$0")/compose.sh
state=$(mktemp -d)
export BUNNY_UI_STATE_DIR=$state
cleanup() {
    status=$?
    (( status == 0 )) || "$installer" logs --tail 100 || true
    "$installer" down --volumes || true
    rm -rf -- "$state"
    exit "$status"
}
trap cleanup EXIT

# This waits for the migration and for the health check of each service.
"$installer" up "$@"
address=http://127.0.0.1:${BUNNY_UI_APP_PORT:-4180}
curl --fail --silent --show-error "$address/readyz"
page=$(curl --fail --silent --show-error "$address/")
grep -Fqi '<!doctype html>' <<< "$page"

# The image must hold programs for this processor, and load the parts that a start may not need.
"$installer" exec -T app python - "$(uname -m)" <<'EOT'
import sys
import sysconfig

import bleak
import dbus_fast
import meshcore
import re2
import zeroconf

platform = sysconfig.get_platform()
assert platform == f"linux-{sys.argv[1]}", platform
assert re2.fullmatch("mesh+", "meshhh")
print("Checked the installation on", platform)
EOT
mapfile -t containers < <("$installer" ps --quiet)
docker stats --no-stream "${containers[@]}"
