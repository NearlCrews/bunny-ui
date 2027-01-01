#!/usr/bin/env bash
# Check the real Compose merge without creating containers or contacting a registry.
set -euo pipefail

installer=$(dirname -- "$0")/compose.sh
state=$(mktemp -d)
trap 'rm -rf -- "$state"' EXIT
export BUNNY_UI_STATE_DIR=$state
unset BUNNY_UI_ENABLE_PUBLISHER BUNNY_UI_PUBLISHER_IMAGE
export BUNNY_UI_IMAGE=registry.example:5000/mesh/app:candidate

publisher_image() {
    "$installer" config --images | sort -u
}

# A new production installation pulls a matching publisher, with private persistent state.
"$installer" config --format json | python3 -c '
import json, os, sys
services = json.load(sys.stdin)["services"]
publisher = services["publisher"]
assert publisher["image"] == "registry.example:5000/mesh/app-publisher:candidate"
assert publisher["restart"] == "unless-stopped" and "build" not in publisher
assert not any(publisher.get(key) for key in ("ports", "devices", "secrets"))
assert publisher["read_only"] and set(publisher["networks"]) == {"web"}
root = os.environ["BUNNY_UI_STATE_DIR"] + "/publisher/"
mounts = {name: {v["source"] for v in s.get("volumes", [])} for name, s in services.items()}
assert mounts["publisher"] == {root + "sockets", root + "state"}
assert {name for name, paths in mounts.items() if root + "state" in paths} == {"publisher"}
assert {name for name, paths in mounts.items() if root + "sockets" in paths} == {"publisher", "connectors"}
'
# Older installations keep their saved names dormant until their operator opts in.
mkdir "$state/secrets"
services=$("$installer" config --services)
if grep -Fxq publisher <<< "$services"; then exit 1; fi
BUNNY_UI_ENABLE_PUBLISHER=true publisher_image | grep -Fx 'registry.example:5000/mesh/app-publisher:candidate'
mkdir "$state/publisher"
publisher_image | grep -Fx 'registry.example:5000/mesh/app-publisher:candidate'
BUNNY_UI_PUBLISHER_IMAGE=registry.example/custom:stable publisher_image | grep -Fx 'registry.example/custom:stable'

BUNNY_UI_IMAGE=registry.example:5000/mesh/app publisher_image | grep -Fx 'registry.example:5000/mesh/app-publisher:latest'
digest=sha256:$(printf '%064d' 1)
export BUNNY_UI_IMAGE="registry.example/app@$digest"
if "$installer" config --quiet 2>"$state/error"; then exit 1; fi
grep -Fq BUNNY_UI_PUBLISHER_IMAGE "$state/error"
BUNNY_UI_PUBLISHER_IMAGE="registry.example/publisher@$digest" publisher_image | grep -Fx "registry.example/publisher@$digest"

# Without a choice, an installation uses the published release.
unset BUNNY_UI_IMAGE
publisher_image | grep -Fx 'ghcr.io/nearlcrews/bunny-ui-publisher:latest'
"$installer" config --images | grep -Fx 'ghcr.io/nearlcrews/bunny-ui:latest'
for options in '--build' '--usb --build'; do
    # shellcheck disable=SC2086
    if BUNNY_UI_IMAGE=registry.example/app:1 "$installer" up $options 2>"$state/error"; then exit 1; fi
    grep -Fq 'either BUNNY_UI_IMAGE or --build' "$state/error"
done

# The radios of this computer are a remembered choice, and Bluetooth is a second one.
services=$("$installer" config --services)
if grep -Fxq finder <<< "$services"; then exit 1; fi
radios() {
    "$installer" config --format json | python3 -c '
import json, sys
services = json.load(sys.stdin)["services"]
finder, connectors = services["finder"], services["connectors"]
assert finder["image"] == services["app"]["image"] and finder["restart"] == "unless-stopped"
assert len(connectors["device_cgroup_rules"]) == 2 and int(connectors["group_add"][0]) >= 0
used = {"BUNNY_UI_BLUETOOTH_ENABLED" in s["environment"] for s in (finder, connectors)}
assert used == {sys.argv[1] == "bluetooth"}, used
' "$1"
}
mkdir "$state/finder"
radios usb
mkdir "$state/bluetooth"
radios bluetooth

# The state directory identifies a local database, even when the operator switches Docker contexts.
for command in up down backup ps logs exec; do
    if DOCKER_CONTEXT='' DOCKER_HOST=tcp://127.0.0.1:1 "$installer" "$command" 2>"$state/error"; then exit 1; fi
    grep -Fq 'local Docker Engine' "$state/error"
done
