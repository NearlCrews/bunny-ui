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

# A setting is remembered in a file that is read, and never executed.
setting() { # NAME
    "$installer" config --format json | python3 -c '
import json, sys
app = json.load(sys.stdin)["services"]["app"]
print(app["environment"].get(sys.argv[1]), app["ports"][0]["host_ip"], app["ports"][0]["published"])
' "$1"
}
refused() { # MESSAGE COMMAND...
    local message=$1
    shift
    if "$@" > /dev/null 2>"$state/error"; then exit 1; fi
    grep -Fq -- "$message" "$state/error" || { cat "$state/error" >&2; exit 1; }
}
cat > "$state/settings" <<'EOT'
BUNNY_UI_APP_PORT=4190
BUNNY_UI_PUBLIC_ORIGIN=https://mesh.example.net
NAME_OF_A_NEWER_INSTALLER=$(touch executed)
EOT
[[ $(setting BUNNY_UI_PUBLIC_ORIGIN) == 'https://mesh.example.net 127.0.0.1 4190' ]]
[[ $(setting BUNNY_UI_ALLOW_INSECURE_HTTP) == 'false 127.0.0.1 4190' ]]
[[ $(BUNNY_UI_APP_PORT=4191 setting BUNNY_UI_PUBLIC_ORIGIN) == 'https://mesh.example.net 127.0.0.1 4191' ]]
[[ $(BUNNY_UI_PUBLIC_ORIGIN='' setting BUNNY_UI_PUBLIC_ORIGIN) == 'http://127.0.0.1:4190 127.0.0.1 4190' ]]
# The word for a proxy on this computer never reaches the app.
echo 'BUNNY_UI_TRUSTED_PROXY_IPS=host' > "$state/settings"
[[ $(setting BUNNY_UI_TRUSTED_PROXY_IPS) == ' 127.0.0.1 4180' ]]
# shellcheck disable=SC2016 # Nothing here may expand.
for line in 'BUNNY_UI_APP_PORT=$(touch executed)' 'BUNNY_UI_APP_PORT=4190; touch executed' \
    'BUNNY_UI_PUBLIC_ORIGIN=https://mesh.example.net/"path"' 'BUNNY_UI_TRUSTED_PROXY_IPS=`id`'; do
    printf '\n%s\n' "$line" > "$state/settings"
    refused "Line 2 of $state/settings" "$installer" config --quiet
done
rm "$state/settings"
BUNNY_UI_APP_PORT=zero refused 'The value of BUNNY_UI_APP_PORT' "$installer" config --quiet
if [[ -e executed || -e $state/executed ]]; then exit 1; fi

# The installed version stays until another one is asked for.
cat > "$state/installed" <<EOT
app=registry.example/mesh/app@$digest
publisher=registry.example/mesh/app-publisher@$digest
EOT
images() { "$installer" config --images | sort -u; }
images | grep -Fx "registry.example/mesh/app@$digest"
images | grep -Fx "registry.example/mesh/app-publisher@$digest"
BUNNY_UI_IMAGE=registry.example/other:2 images | grep -Fx 'registry.example/other-publisher:2'
printf 'app=%s\npublisher=%s\n' "$digest" "$digest" > "$state/installed"
images | grep -Fx "$digest"
echo 'app=latest' > "$state/installed"
refused "Line 1 of $state/installed" "$installer" config --quiet
rm "$state/installed"

# CI runs every part of the real test.
parts=$(sed -n 's/^parts=(\(.*\))$/\1/p' "$(dirname -- "$0")/test_restore.sh")
[[ -n $parts ]] && grep -Fq "part: [${parts// /, }]" "$(dirname -- "$0")/../.github/workflows/verify.yml"

# A command inside <<< can fail without a word, and its empty answer would look like a true one.
if grep -nE '<<< "\$\((docker|query|"\$\{compose)' "$installer"; then exit 1; fi

# Only the option opens a port to other devices, and only on an address of a home network.
phone_port() {
    "$installer" config --format json | python3 -c '
import json, sys
services = json.load(sys.stdin)["services"]
assert "ports" not in services["connectors"]
phones = services.get("phones")
if phones:
    (port,) = phones["ports"]
    assert phones["image"] == services["app"]["image"] and phones["restart"] == "unless-stopped"
    assert set(phones["networks"]) == {"web"}
    assert not any(phones.get(key) for key in ("secrets", "volumes", "devices"))
    shown = services["connectors"]["environment"]
    assert shown["BUNNY_UI_VIRTUAL_NODE_HOST_ADDRESS"] == port["host_ip"]
    assert shown["BUNNY_UI_VIRTUAL_NODE_PORT"] == port["published"] == str(port["target"])
    print(port["host_ip"], port["published"])
'
}
[[ -z $(BUNNY_UI_VIRTUAL_NODE_HOST_ADDRESS=0.0.0.0 phone_port) ]]
echo 'phones=192.168.1.20' > "$state/settings"
[[ $(BUNNY_UI_VIRTUAL_NODE_HOST_ADDRESS=0.0.0.0 phone_port) == '192.168.1.20 4403' ]]
[[ $(BUNNY_UI_VIRTUAL_NODE_PORT=4405 phone_port) == '192.168.1.20 4405' ]]
rm "$state/settings"
for address in 0.0.0.0 127.0.0.1 203.0.113.7 172.32.0.1 192.168.1 phone; do
    refused "$address is not an address of a home network" "$installer" up --phones "$address"
done
refused 'for example: up --phones ' "$installer" up --phones
refused 'for example: up --phones ' "$installer" up --phones --usb

# An option in the wrong place must not start something else.
refused 'Put --usb directly after up' "$installer" up --wait-timeout 5 --usb

# The state directory identifies a local database, even when the operator switches Docker contexts.
for command in up update down backup restore ps logs exec; do
    if DOCKER_CONTEXT='' DOCKER_HOST=tcp://127.0.0.1:1 "$installer" "$command" 2>"$state/error"; then exit 1; fi
    grep -Fq 'local Docker Engine' "$state/error"
done

# A stand-in for Docker reports another processor. Nothing contacts an engine or a registry.
unset BUNNY_UI_ENABLE_PUBLISHER
mkdir "$state/bin"
cat > "$state/bin/docker" <<'EOT'
#!/usr/bin/env bash
case "$1" in
    context) echo unix:///nonexistent ;;
    version) echo "$ENGINE" ;;
    ps) ;;
    pull)
        echo "$DOCKER_DEFAULT_PLATFORM $2" >> "$PULLS"
        if [[ $2 == "$MISSING" ]]; then echo 'manifest unknown' >&2; exit 1; fi
        ;;
    volume) ;;
    run)
        echo "$*" >> "$PULLS"
        [[ $* == *'import bunnyui.runtime.phone_port' && -z ${OLD_IMAGE:-} ]]
        ;;
    image) if [[ ${*: -1} == "$FOREIGN" ]]; then echo "$FOREIGN_ARCH"; else echo "$ENGINE"; fi ;;
    compose) echo "$*" >> "$PULLS"; exit 1 ;;
    *) exit 1 ;;
esac
EOT
# An empty list stands for a computer without this command.
cat > "$state/bin/ip" <<'EOT'
#!/usr/bin/env bash
[[ -n ${ADDRESSES:-} ]] || exit 127
for address in $ADDRESSES; do echo "2: eth0    inet $address/24 brd 192.168.1.255 scope global eth0"; done
EOT
chmod +x "$state/bin/docker" "$state/bin/ip"
app=registry.example/mesh/app:1 publisher=registry.example/mesh/app-publisher:1
# Start with an engine, a missing image, a foreign image, and its processor. Check the words.
refused_image() {
    : > "$state/pulls"
    if ENGINE=$1 MISSING=$2 FOREIGN=$3 FOREIGN_ARCH=$4 PULLS="$state/pulls" PATH="$state/bin:$PATH" \
        DOCKER_CONTEXT='' DOCKER_HOST='' DOCKER_DEFAULT_PLATFORM=linux/s390x \
        BUNNY_UI_STATE_DIR="$state/foreign" BUNNY_UI_IMAGE=$app "$installer" up 2>"$state/error"; then exit 1; fi
    grep -Fq "$5" "$state/error"
}
refused_image arm '' '' '' '64-bit version of Raspberry Pi OS'
if [[ -s $state/pulls || -e $state/foreign ]]; then exit 1; fi
for image in "$app" "$publisher"; do
    refused_image arm64 "$image" '' '' "could not get $image. If the lines above say that it has no ARM version"
    refused_image arm64 '' "$image" amd64 "$image does not run on the processor of this computer"
    refused_image amd64 '' "$image" arm64 "$image does not run on the processor of this computer"
done
grep -Fxq "linux/amd64 $publisher" "$state/pulls"
# A failed download on x86-64 says nothing about ARM.
refused_image amd64 "$app" '' '' 'manifest unknown'
if grep -Fq ARM "$state/error"; then exit 1; fi

# A start that waited for another command uses the version and the settings from after the wait.
mkdir -m 700 "$state/waiting"
record() { # DIGIT PORT
    local digest
    digest=sha256:$(printf '%064d' "$1")
    printf 'app=registry.example/app@%s\npublisher=registry.example/app-publisher@%s\n' "$digest" "$digest" > "$state/waiting/installed"
    echo "BUNNY_UI_APP_PORT=$2" > "$state/waiting/settings"
}
record 1 4190
: > "$state/pulls"
exec 7>"$state/waiting/install.lock"
flock 7
(
    exec 7>&-
    ENGINE=amd64 MISSING='' FOREIGN='' PULLS="$state/pulls" PATH="$state/bin:$PATH" DOCKER_CONTEXT='' DOCKER_HOST='' \
        BUNNY_UI_STATE_DIR="$state/waiting" "$installer" up > /dev/null 2>"$state/error"
) &
sleep 1
if [[ -s $state/pulls ]]; then exit 1; fi
record 2 4191
exec 7>&-
if wait "$!"; then exit 1; fi
grep -Fq "registry.example/app@sha256:$(printf '%064d' 2)" "$state/pulls"
if grep -Fq "$digest" "$state/pulls"; then exit 1; fi

# An address that the router has changed stops no start. Only a new one has to be there.
phone=$state/phone
mkdir -p "$phone/checkout"
mkdir -m 700 "$phone/state" "$phone/state/secrets"
echo false > "$phone/state/secrets/fixture_mode"
cp -R "$(dirname -- "$0")" "$phone/checkout/deploy"
git -C "$phone/checkout" init --quiet --initial-branch main
git -C "$phone/checkout" add --all
git -C "$phone/checkout" -c user.name=Test -c user.email=test@example.invalid commit --quiet --message test
printf 'app=registry.example/app@%s\n' "$digest" > "$phone/state/installed"
# Start with these addresses, and stop at the first use of Compose.
with_addresses() { # ADDRESSES COMMAND...
    : > "$state/pulls"
    if ADDRESSES=$1 ENGINE=amd64 MISSING='' FOREIGN='' PULLS="$state/pulls" PATH="$state/bin:$PATH" DOCKER_CONTEXT='' \
        DOCKER_HOST='' BUNNY_UI_STATE_DIR="$phone/state" "$phone/checkout/deploy/compose.sh" "${@:2}" > "$state/error" 2>&1; then exit 1; fi
}
opens() { grep -q '^compose .*compose.install-phones.yaml' "$state/pulls"; }
starts_without_phones() {
    grep -q '^compose ' "$state/pulls" || { cat "$state/error" >&2; exit 1; }
    if opens; then exit 1; fi
    grep -Fxq 'phones=192.168.1.20' "$phone/state/settings"
}
echo 'phones=192.168.1.20' > "$phone/state/settings"
with_addresses '127.0.0.1 192.168.1.2' up
starts_without_phones
grep -Fq 'does not have the address 192.168.1.20 now' "$state/error"
with_addresses '127.0.0.1 192.168.1.2' update
starts_without_phones
printf 'format=1\nstage=1\napp=registry.example/app@%s\n' "$digest" > "$phone/state/update"
with_addresses '127.0.0.1 192.168.1.2' up
starts_without_phones
rm "$phone/state/update"
for addresses in '127.0.0.1 192.168.1.20' ''; do
    for command in up update; do
        with_addresses "$addresses" "$command"
        opens || { cat "$state/error" >&2; exit 1; }
    done
done
with_addresses '127.0.0.1 192.168.1.2' up --phones 192.168.1.21
grep -Fq 'does not have the address 192.168.1.21. Nothing has changed.' "$state/error"
if grep -q '^compose ' "$state/pulls"; then exit 1; fi
with_addresses '' up --phones 192.168.1.21
opens
# An image without the program for phones starts without them.
for command in up update; do
    OLD_IMAGE=1 with_addresses '127.0.0.1 192.168.1.20' "$command"
    starts_without_phones
done
OLD_IMAGE=1 with_addresses '127.0.0.1 192.168.1.21' up --phones 192.168.1.21
grep -Fq 'too old for --phones. Nothing has changed.' "$state/error"
if grep -q '^compose ' "$state/pulls"; then exit 1; fi

# Notes of an update that are damaged, or from a newer installer, always name a way to go on.
notes=$phone/state/update
HOME=$phone/home
export HOME
make_dump() { # DIRECTORY TIME
    mkdir -p "$1"
    printf 'PGDMP and more' > "$1/database.dump"
    printf 'app=registry.example/app@%s\n' "$digest" > "$1/version"
    touch --date "$2" "$1/database.dump"
}
make_dump "$HOME/bunny-ui-backup.older" 2026-01-01
make_dump "$HOME/bunny-ui-backup.newer" 2026-01-02
make_dump "$phone/elsewhere" 2025-01-01
# The dump of this one was never complete.
mkdir "$HOME/bunny-ui-backup.cut"
echo PGDMP > "$HOME/bunny-ui-backup.cut/database.dump.partial"
refused_notes() { # WORDS
    for command in up update; do
        with_addresses '127.0.0.1 192.168.1.20' "$command"
        grep -Fq -- "$1" "$state/error" || { cat "$state/error" >&2; exit 1; }
        if grep -q '^compose ' "$state/pulls"; then exit 1; fi
    done
}
way="BUNNY_UI_STATE_DIR=$phone/state ./deploy/compose.sh restore"
whole=$(printf 'app=registry.example/app@%s\nbackup=%s\nformat=1\nstage=1' "$digest" "$phone/elsewhere")
echo "$phone/elsewhere" > "$phone/state/last-backup"
# Cut at each line, in the middle of a line, empty, and filled with zeros.
for length in 0 20 100 $((${#whole} - 8)) $((${#whole} - 1)); do
    printf %s "${whole:0:length}" > "$notes"
    refused_notes "are damaged. To return to the version and the data of the last backup, run: $way $phone/elsewhere"
done
head -c 300 /dev/zero > "$notes"
refused_notes "run: $way $phone/elsewhere"
with_addresses '' backup
grep -Fq "run: $way $phone/elsewhere" "$state/error"
# Without the note of the last backup, the newest complete one counts.
for last in "$phone/missing" "$HOME/bunny-ui-backup.cut" ''; do
    printf %s "$last" > "$phone/state/last-backup"
    refused_notes "run: $way $HOME/bunny-ui-backup.newer"
done
# A restore goes on, and names the files that are not as in the release.
echo '# Changed' >> "$phone/checkout/deploy/compose.yaml"
with_addresses '127.0.0.1 192.168.1.20' restore "$HOME/bunny-ui-backup.newer"
grep -q '^compose ' "$state/pulls"
grep -Fq 'These files are not as in the release: deploy/compose.yaml. If you did not change them' "$state/error"
[[ -e $notes ]]
rm -r "$HOME"
refused_notes "start the installed version: mv $notes $notes.damaged && BUNNY_UI_STATE_DIR=$phone/state ./deploy/compose.sh up"
# The notes of a newer installer are not damaged, so a restore does not replace them either.
make_dump "$HOME/bunny-ui-backup.newer" 2026-01-02
printf 'format=2\nphase=new\n' > "$notes"
refused_notes 'An installer of another version began an update'
with_addresses '127.0.0.1 192.168.1.20' restore "$HOME/bunny-ui-backup.newer"
grep -Fq 'get the newest files with git pull, and then run: BUNNY_UI' "$state/error"
if grep -Fq damaged "$state/error" || grep -q '^compose ' "$state/pulls"; then exit 1; fi
# Notes that are whole go on as before.
printf '%s\n' "$whole" > "$notes"
with_addresses '127.0.0.1 192.168.1.20' up
grep -q '^compose ' "$state/pulls"
