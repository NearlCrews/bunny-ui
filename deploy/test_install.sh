#!/usr/bin/env bash
# Check the real Compose merge without creating containers or contacting a registry.
set -euo pipefail

installer=$(dirname -- "$0")/compose.sh
state=$(mktemp -d)
# Most checks fail without a word, so a failure prints the last steps.
exec {steps}> "$state/steps"
BASH_XTRACEFD=$steps
ended() {
    local status=$?
    set +x
    (( status == 0 )) || tail -n 25 "$state/steps" >&2
    rm -rf -- "$state"
}
trap ended EXIT
set -x
export BUNNY_UI_STATE_DIR=$state
unset BUNNY_UI_ENABLE_PUBLISHER BUNNY_UI_PUBLISHER_IMAGE
export BUNNY_UI_IMAGE=registry.example:5000/mesh/app:candidate

publisher_image() {
    "$installer" config --images | sort -u
}

# Before bash 5.3, a bare "return" in a function that a trap calls gives the status from before the
# trap. So each one names its status.
if grep -nE '(^|[;&|{ ])return *($|[;}])' "${installer%/*}"/{compose,update-button}.sh >&2; then exit 1; fi

# A new production installation pulls a matching publisher, with private persistent state.
"$installer" config --format json | python3 -c '
import json, os, sys
services = json.load(sys.stdin)["services"]
publisher = services["publisher"]
assert publisher["image"] == "registry.example:5000/mesh/app-publisher:candidate"
assert publisher["restart"] == "unless-stopped" and "build" not in publisher
assert not any(publisher.get(key) for key in ("ports", "devices", "secrets"))
assert publisher["read_only"] and set(publisher["networks"]) == {"tailnet"}
root = os.environ["BUNNY_UI_STATE_DIR"] + "/publisher/"
mounts = {name: {v["source"] for v in s.get("volumes", [])} for name, s in services.items()}
assert mounts["publisher"] == {root + "sockets", root + "state", root + "web"}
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
[[ $(stat -c %a "$state/finder") == 770 ]]
mkdir "$state/bluetooth"
radios bluetooth
# The choice against radios wins over the directories.
touch "$state/no-usb"
services=$("$installer" config --services)
if grep -Fxq finder <<< "$services"; then exit 1; fi
rm "$state/no-usb"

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
for value in zero 65536 99999; do
    BUNNY_UI_APP_PORT=$value refused 'The value of BUNNY_UI_APP_PORT' "$installer" config --quiet
done
[[ $(BUNNY_UI_APP_PORT=65535 setting NONE) == 'None 127.0.0.1 65535' ]]
# The connectors accept no other form, and they start after the point from which nothing returns.
for value in Key a:b -a a- "$(printf 'a%.0s' {1..65})"; do
    BUNNY_UI_OBSERVATION_FINGERPRINT_KEY_ID=$value refused 'The value of BUNNY_UI_OBSERVATION' "$installer" config --quiet
done
BUNNY_UI_OBSERVATION_FINGERPRINT_KEY_ID=$(printf 'a%.0s' {1..64}) "$installer" config --quiet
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

# Two small functions of the installer, on their own.
eval "$(sed -n '/^is_newer() /,/^}/p; /^repository() /,/^}/p' "$installer")"
is_newer v0.9.10 v0.9.9
is_newer v1.2.0 v1.2.0-rc1
is_newer v1.2.1 v1.2.0-rc1
if is_newer v0.9.9 v0.9.10 || is_newer v1.2.0 v1.2.0 || is_newer v1.1.9 v1.2.0-rc1; then exit 1; fi
for name in registry.example:5000/mesh/app{,:1.2,@"$digest",:1.2@"$digest"}; do
    [[ $(repository "$name") == registry.example:5000/mesh/app ]]
done

# The files of a new version are tried in a directory that never stays.
eval "$(sed -n '/^check_new_installer() /,/^}/p' "$installer")"
mkdir -p "$state/new-files/deploy"
for command in 'echo image' 'exit 1'; do
    echo "$command" > "$state/new-files/deploy/compose.sh"
    # shellcheck disable=SC2034,SC2317,SC2329 # The function of the installer uses these.
    said=$(
        again=(env bash compose.sh) new_app=app new_publisher=''
        repo() { tar --create --directory "$state/new-files" deploy; }
        docker() { echo "got ${!#}"; }
        name_full_disk() { [[ -d $state/update.files ]] && echo 'Full. '; }
        fail() { echo "$1"; exit 1; }
        check_new_installer HEAD
    ) || [[ $command == 'exit 1' && $said == 'Full. The files of the new version do not work here.'* ]]
    [[ ! -e $state/update.files ]]
done

# A power failure can leave a file of the update missing, empty, or only zeros, and even Git may not
# see it. Such a file comes back. Any other file can be the work of a person, so nothing changes.
# shellcheck disable=SC2030,SC2034,SC2317,SC2329 # The functions of the installer use these.
(
    eval "$(sed -n '/^repo() /,/^# Two installations can share/p; /^move_files() /,/^}/p' "$installer")"
    full_disk() { return 1; }
    root=$state/torn
    declare -A journal
    save() { git add --all && git -c user.name=Test -c user.email=test@example.invalid commit --quiet --message "$1"; }
    lose() { # FILE, which keeps its size and time
        local size
        size=$(stat --format %s "$1")
        head --bytes "$size" /dev/zero > "$1"
        touch --date '2020-01-01' "$1"
    }
    git init --quiet "$root"
    cd "$root"
    git config core.trustctime false
    for file in a b c d kept turns; do seq 50 > "$file"; done
    : > empty
    save old
    journal[from]=$(git rev-parse HEAD)
    for file in a b c; do seq 2 51 > "$file"; done
    : > empty-too
    rm d turns
    mkdir -p turns/deep
    echo run > turns/deep/script
    chmod +x turns/deep/script
    save new
    journal[commit]=$(git rev-parse HEAD)
    for commit in "${journal[@]}"; do
        fresh() {
            rm -f a b c
            git reset --quiet --hard "$commit"
            touch --date '2020-01-01' a b c
            git update-index -q --refresh
        }
        fresh
        lose a
        [[ -z $(git status --porcelain) ]]
        : > b
        rm c
        echo mine > kept
        mend_files
        [[ $(git status --porcelain) == ' M kept' && $(< kept) == mine ]]
        cmp a <(git show "$commit:a")
        # With an index that Git cannot read, too.
        lose a
        : > .git/index
        mend_files
        cmp a <(git show "$commit:a")
        # A lock from before the computer started belongs to nobody. Any other lock stays.
        touch --date '2020-01-01' .git/{index,HEAD,bunny-ui}.lock .git/refs/heads/old.lock
        touch --date '1 hour' .git/shallow.lock
        touch .git/packed-refs.lock
        drop_old_locks
        [[ $(cd .git && find . -name '*.lock' | sort | xargs) == './bunny-ui.lock ./packed-refs.lock' ]]
        rm .git/{bunny-ui,packed-refs}.lock
        lose a
        touch .git/index.lock
        if mend_files; then exit 1; fi
        rm .git/index.lock
        fresh
        lose a
        echo mine > b
        if mend_files; then exit 1; fi
        [[ $(< b) == mine ]] && ! grep -qz . a
        # The files move to the other version, and what a person has changed stays.
        for target in "${journal[@]}"; do
            fresh
            [[ $target != "$commit" ]] || continue
            echo mine > kept
            echo ready > mine
            git add kept
            move_files "$target"
            [[ $(git rev-parse HEAD) == "$target" && $(git symbolic-ref HEAD) == refs/heads/* ]]
            [[ $(git status --porcelain) == $'M  kept\n?? mine' ]]
            rm mine
        done
    done
    [[ ! -e .git/bunny-ui.files ]]
)

# CI runs every part of the real tests, and a release waits for those of the update.
workflows=$(dirname -- "$0")/../.github/workflows
parts=$(sed -n 's/^parts=(\(.*\))$/\1/p' "$(dirname -- "$0")/test_restore.sh")
[[ -n $parts ]]
grep -Fq "part: [${parts// /, }]" "$workflows/verify.yml"
parts=$(sed -n 's/.*part =~ ^(\(.*\)|all).*/\1/p' "$(dirname -- "$0")/test_update.sh")
[[ -n $parts ]]
for part in ${parts//|/ }; do grep -Fxq "          - part: $part" "$workflows/update-release.yml"; done
for file in verify publish-images; do
    grep -Fxq '    uses: ./.github/workflows/update-release.yml' "$workflows/$file.yml"
done
grep -Eq '^    needs: \[.*\bupdate\b.*\]$' "$workflows/publish-images.yml"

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
for address in 0.0.0.0 127.0.0.1 203.0.113.7 172.32.0.1 192.168.1 192.168.1.999 192.168.01.20 10.256.0.1 phone; do
    refused "$address is not an address of a home network" "$installer" up --phones "$address"
done
refused 'for example: up --phones ' "$installer" up --phones
refused 'for example: up --phones ' "$installer" up --phones --usb

# An option in the wrong place must not start something else.
refused 'Put --usb directly after up' "$installer" up --wait-timeout 5 --usb
refused 'Put --no-usb directly after up' "$installer" up --wait-timeout 5 --no-usb
refused 'Put --tailscale directly after up' "$installer" up --wait-timeout 5 --tailscale
for name in bunny.ui ridge- 'a b' "$(printf 'a%.0s' {1..41})"; do
    refused 'Use 1 to 40 letters, digits, and hyphens' "$installer" up --tailscale "$name"
done
BUNNY_UI_FIXTURE_MODE=true refused 'without fictional data' "$installer" up --tailscale --usb
for option in --usb --bluetooth; do
    refused 'Use --no-usb without' "$installer" up --no-usb "$option"
done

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
        [[ $* == *'import bunnyui.runtime.phone_port' ]] && exit "${PHONE_PROBE:-0}"
        exit 1
        ;;
    image)
        [[ -z $MISSING || ${*: -1} != "$MISSING" ]] || exit 1
        if [[ ${*: -1} == "$FOREIGN" ]]; then echo "$FOREIGN_ARCH"; else echo "$ENGINE"; fi ;;
    compose)
        # The installer first looks for the plugin, and for an app that has the port already.
        case "$*" in 'compose version' | *' ps --quiet app') exit ;; esac
        echo "$*" >> "$PULLS"
        exit 1
        ;;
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
# The port check makes one connection, so the tests need a port that is free here.
port=$(python3 -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])')
export BUNNY_UI_APP_PORT=$port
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

# What is missing is named before a download. This stand-in has an engine only when it is told.
mkdir "$state/first"
cat > "$state/first/docker" <<'EOT'
#!/usr/bin/env bash
echo "$*" >> "$CALLS"
case "$*" in
    'compose version') [[ $HAS != *no-compose* ]] ;;
    context*) echo "unix://$SOCKET" ;;
    version*) [[ $HAS != *no-engine* ]] && echo amd64 ;;
    pull*-local:*) exit 1 ;;
    pull*) [[ $HAS != *no-download* ]] ;;
    image*Architecture*) echo amd64 ;;
    image*) echo sha256:0000000000000000000000000000000000000000000000000000000000000000 ;;
    run*--entrypoint\ python\ [!-]*' -c '*from\ alembic*)
        [[ $HAS != *no-probe* ]] || exit 125
        [[ $HAS == *old* ]] || echo 20270101_36 ;;
    run*) mkdir -p "$BUNNY_UI_STATE_DIR/secrets"
        echo false > "$BUNNY_UI_STATE_DIR/secrets/fixture_mode"
        echo made-up_Token > "$BUNNY_UI_STATE_DIR/secrets/setup_token" ;;
    *'ps --quiet app') [[ $HAS != *running* ]] || echo 0123456789ab ;;
    'ps --all --quiet'*finder) [[ $HAS != *finder* ]] || echo ba9876543210 ;;
    'ps --all --no-trunc'*service=connectors*) [[ $HAS != *older* ]] || echo c0c0c0c0c0c0 older-connectors-1 ;;
    'ps --all --no-trunc'*'compose.service '*) [[ $HAS != *no-list* ]] || exit 1
        echo "${LOST/0/d} bunny-ui-app-1"
        # Docker 29 lists a container that it lost with its ID and an empty name.
        [[ $HAS != *lost* ]] || echo "$LOST " ;;
    'info '*DockerRootDir*) echo '/var/lib/docker here' ;;
    inspect*Config.Env*) printf '%s\n' "$OLDER" ;;
    inspect*State.Status*)
        echo '00000000000d database 0 2026-01-01T00:00:00Z running healthy'
        # The app is there at every first look, and gone at the second one.
        [[ $HAS == *vanishes* ]] && (( $(grep -c '^inspect.*State.Status' "$CALLS") % 2 == 0 )) ||
            echo '0123456789ab app 0 2026-01-01T00:00:00Z running healthy' ;;
    inspect*) echo '0123456789ab app 0 2026-01-01T00:00:00Z running healthy' ;;
    *' web-name'*)
        # The installer holds no lock while it waits, and the input of the command stays open.
        flock --nonblock "$BUNNY_UI_STATE_DIR/install.lock" true || exit 1
        if read -r -t 0.2; then exit 1; elif (( $? <= 128 )); then exit 1; fi
        echo 'Approve BunnyUI in Tailscale' >&2
        [[ $HAS != *changed-on-page* ]] || exit 3
        [[ $HAS != *no-approval* ]] && echo https://bunnyui.fictional.ts.net ;;
    compose*'FROM auth_owner'*) if [[ $HAS == *owner* ]]; then echo 1; else echo 0; fi ;;
    *'pg_restore --schema=public --data-only'*)
        printf 'COPY public.alembic_version (version_num) FROM stdin;\n20270101_36\n'
        [[ $HAS != *broken-dump* ]] ;;
    compose*'SELECT to_regclass'*alembic*) [[ $HAS != *data* ]] || echo alembic_version ;;
    compose*'SELECT version_num'*) echo 20270101_36 ;;
    compose*' up '*database) ;;
    compose*' up '*) [[ $HAS != *no-start* ]] ;;
esac
EOT
cat > "$state/first/getent" <<'EOT'
#!/usr/bin/env bash
[[ $HAS != *no-group* && $2 == dialout ]] && echo dialout:x:20:
EOT
chmod +x "$state/first"/*
calls="$state/calls"
first() { # HAS OPTION...
    first_command "$1" up "${@:2}"
}
LOST=$(printf '0%.0s' {1..64})
export LOST
first_command() { # HAS COMMAND...
    local has=$1
    shift
    : > "$calls"
    HAS=$has CALLS="$calls" SOCKET=${socket:-/nonexistent} PATH="$state/first:$PATH" \
        DOCKER_CONTEXT='' DOCKER_HOST='' BUNNY_UI_STATE_DIR="$new" BUNNY_UI_IMAGE=${image-$app} "$installer" "$@"
}
new="$state/new"
before_download() { # MESSAGE HAS OPTION...
    refused "$1" first "${@:2}"
    if grep -q '^pull' "$calls"; then exit 1; fi
}
before_download 'The Compose plugin of Docker is missing. Nothing has changed. See https://docs.docker.com/' no-compose
before_download 'Docker does not answer. Nothing has changed. To start it, run: sudo systemctl start docker' no-engine
socket=/run/user/1000/docker.sock before_download 'run: systemctl --user start docker' no-engine
python3 -c 'import socket, sys; socket.socket(socket.AF_UNIX).bind(sys.argv[1])' "$state/closed.sock"
chmod 000 "$state/closed.sock"
# shellcheck disable=SC2016 # The person runs this text.
socket="$state/closed.sock" before_download 'sudo usermod -aG docker "$USER"' no-engine
# A system without the program: only what the installer itself needs is on the path.
mkdir "$state/none"
for program in bash env dirname realpath sha256sum id cat stat sort mv; do
    ln -s "$(type -P "$program")" "$state/none/$program"
done
refused 'Docker is not installed. See https://docs.docker.com/' env PATH="$state/none" "$installer" up
if [[ -e $new ]]; then exit 1; fi

# Compose fails on a container that Docker lost in a power failure, so its rest has to go first.
rest="/var/lib/docker\\ here/containers/$LOST"
before_download "sudo systemctl stop docker.socket docker && sudo rm -r -- $rest && sudo systemctl start docker && " lost
socket=/run/user/1000/docker.sock before_download \
    "systemctl --user stop docker && rm -r -- $rest && systemctl --user start docker && " lost
before_download 'Docker does not list its containers. Nothing has changed.' no-list

# A port of another program is named before the download. The port of this installation is not.
high=$(python3 -c '
import socket
for port in range(65535, 65525, -1):
    try: socket.create_server(("127.0.0.1", port)).close()
    except OSError: continue
    print(port)
    break
')
python3 - "$state/listens" "$port" "$high" <<'EOT' &
import pathlib, socket, sys, time
servers = [socket.create_server(("127.0.0.1", int(port))) for port in sys.argv[2:]]
pathlib.Path(sys.argv[1]).touch()
time.sleep(60)
EOT
listener=$!
for _ in {1..100}; do [[ ! -e $state/listens ]] || break; sleep 0.1; done
[[ -e $state/listens ]]
before_download "Port $port is taken. Run: BUNNY_UI_APP_PORT=$((port + 10)) " ''
BUNNY_UI_APP_PORT=$high before_download "Port $high is taken. Run: BUNNY_UI_APP_PORT=$((high - 10)) " ''
refused 'not get' first 'running no-download'
kill "$listener"
wait "$listener" || true
rm -rf -- "$new"

# The choice against radios holds from the first moment, also when the download fails.
if first no-download --no-usb > /dev/null 2>&1; then exit 1; fi
[[ -e $new/no-usb && ! -e $new/finder ]]
first '' > "$state/said"
if [[ -e $new/finder ]] || grep -Eq 'group|Bluetooth' "$state/said"; then exit 1; fi
# The option brings them back, and its opposite also removes the running finder.
first owner --usb > "$state/said"
[[ ! -e $new/no-usb && -d $new/finder ]]
grep -Fxq "BunnyUI is ready at http://127.0.0.1:$port" "$state/said"
if grep -Fq 'setup=' "$state/said"; then exit 1; fi
mkdir "$new/bluetooth"
first 'owner finder' --no-usb > /dev/null
grep -Fxq 'rm --force ba9876543210' "$calls"
[[ -e $new/no-usb && ! -e $new/bluetooth ]]
if grep -Fq compose.radios.yaml "$calls"; then exit 1; fi
rm -rf -- "$new"

# A new installation looks for radios, and its link carries the token.
BUNNY_UI_PUBLIC_ORIGIN=https://mesh.example.net/ first no-group > "$state/said"
grep -Fxq '  https://mesh.example.net/#setup=made-up_Token' "$state/said"
grep -Fq 'no dialout or uucp group' "$state/said"
grep -Fq compose.radios.yaml "$calls"
[[ -d $new/finder ]]
bluetooth_line='Is your radio on Bluetooth? Run: '
if [[ -S /run/dbus/system_bus_socket && -n $(ls -A /sys/class/bluetooth 2>/dev/null) ]]; then
    grep -Fq "$bluetooth_line" "$state/said"
elif grep -Fq "$bluetooth_line" "$state/said"; then
    exit 1
fi
# The output of an update, of the start inside it, and of the update button goes to a log.
for log in BUNNY_UI_UPDATE_RUN=1 BUNNY_UI_UPDATE_RUN= BUNNY_UI_BUTTON_RUN=true; do
    (export "${log?}"; first '' > "$state/said" 2>&1)
    grep -Fxq 'BunnyUI is ready at https://mesh.example.net/' "$state/said"
    grep -Fq './deploy/compose.sh setup-token' "$state/said"
    if grep -Fq made-up_Token "$state/said"; then exit 1; fi
done
rm -rf -- "$new"
# An earlier installation gets no new right without a request, and no hint.
mkdir -m 700 "$new"
mkdir "$new/secrets"
echo false > "$new/secrets/fixture_mode"
first owner > "$state/said"
if [[ -e $new/finder ]] || grep -Eq 'group|Bluetooth' "$state/said"; then exit 1; fi
rm -rf -- "$new"
refused 'up --no-usb' first no-start
# An app that is gone at the second look does not keep running, even if all others do.
refused 'BunnyUI did not start' first vanishes
rm -rf -- "$new"

# A backup that a restore refuses is none.
first '' > /dev/null 2>&1
mkdir "$state/saved"
HOME=$state/saved refused 'The database is empty, so there is nothing to save. First run: ' first_command '' backup
HOME=$state/saved refused 'The backup failed.' first_command 'data broken-dump' backup
[[ -z $(ls "$state/saved") ]]
HOME=$state/saved first_command data backup > /dev/null
[[ -n $(ls "$state/saved") ]]
rm -rf -- "$new"

# An earlier installer saved no settings. Only a value that is the default of its own name is left out.
for key in 4180 observation-v1; do
    mkdir -m 700 "$new"
    mkdir "$new/secrets"
    echo false > "$new/secrets/fixture_mode"
    OLDER=BUNNY_UI_OBSERVATION_FINGERPRINT_KEY_ID=$key first 'owner older' > /dev/null
    if [[ $key == 4180 ]]; then
        grep -Fxq "BUNNY_UI_OBSERVATION_FINGERPRINT_KEY_ID=$key" "$new/settings"
    elif grep -q KEY_ID "$new/settings"; then
        exit 1
    fi
    rm -rf -- "$new"
done

# The option gives the page an address in Tailscale, and an earlier installation its publisher.
first '' --tailscale --no-usb > "$state/said" 2>"$state/error"
grep -Fxq "BunnyUI is ready at http://127.0.0.1:$port" "$state/said"
grep -Fxq '  https://bunnyui.fictional.ts.net/#setup=made-up_Token' "$state/said"
[[ $(grep -c 'setup=' "$state/said") == 1 && -e $new/no-usb ]]
grep -Fxq 'Approve BunnyUI in Tailscale' "$state/error"
grep -Eq 'exec -T app .* web-name$' "$calls"
rm -rf -- "$new/publisher"
first owner --tailscale Ridge > "$state/said" 2>"$state/error"
grep -Fxq 'In your Tailscale network, open BunnyUI at https://bunnyui.fictional.ts.net' "$state/said"
if grep -Fq 'setup=' "$state/said"; then exit 1; fi
grep -Eq 'exec -T app .* web-name --name ridge$' "$calls"
grep -Fq compose.publisher.yaml "$calls"
# Without the approval, BunnyUI runs on, and the same command continues.
refused 'To go on, run: ' first no-approval --tailscale ridge
grep -Fq 'up --tailscale ridge' "$state/error"
grep -Fxq "  http://127.0.0.1:$port/#setup=made-up_Token" <(first no-approval --tailscale 2>/dev/null || true)
# After a change on the page, the same command would undo it.
if first 'owner changed-on-page' --tailscale ridge > "$state/said" 2>"$state/error"; then exit 1; fi
grep -Fxq 'Approve BunnyUI in Tailscale' "$state/error"
if grep -Fq 'To go on' "$state/error"; then exit 1; fi
# A local build is no download, so the installer may not try to get it.
image='' first owner --build --tailscale > "$state/said" 2>"$state/error"
grep -Fxq 'In your Tailscale network, open BunnyUI at https://bunnyui.fictional.ts.net' "$state/said"
# A plain start asks for nothing, and an old version keeps its services.
first owner > /dev/null
if grep -Fq web-name "$calls"; then exit 1; fi
rm -rf -- "$new/publisher"
refused 'The installed version cannot do this yet' first 'old owner' --tailscale
if [[ -e $new/publisher ]] || grep -Eq ' up |web-name' "$calls"; then exit 1; fi
refused 'The BunnyUI image does not work on this computer' first 'no-probe owner' --tailscale
if [[ -e $new/publisher ]] || grep -Eq ' up |web-name' "$calls"; then exit 1; fi
# What was interrupted comes first, because it can return to an old version.
for stage in 1 2 3; do
    printf 'format=1\nstage=%s\napp=registry.example/app@sha256:%064d\n' "$stage" 1 > "$new/update"
    refused 'First run: ' first owner --tailscale ridge
    grep -Fxq "stage=$stage" "$new/update"
    if [[ -e $new/publisher ]] || grep -Eq ' up |pull|web-name' "$calls"; then exit 1; fi
done
rm "$new/update"
touch "$new/stopped"
refused 'An earlier command was interrupted. Nothing has changed.' first owner --tailscale
[[ -e $new/stopped ]]
rm -rf -- "$new"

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
    if ADDRESSES=$1 ENGINE=amd64 MISSING=${missing:-} FOREIGN='' PULLS="$state/pulls" PATH="$state/bin:$PATH" DOCKER_CONTEXT='' \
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
    PHONE_PROBE=1 with_addresses '127.0.0.1 192.168.1.20' "$command"
    starts_without_phones
done
PHONE_PROBE=1 with_addresses '127.0.0.1 192.168.1.21' up --phones 192.168.1.21
grep -Fq 'too old for --phones, so phones stay off.' "$state/error"
if grep -q '^compose ' "$state/pulls"; then exit 1; fi
# A container that could not run says nothing about the version.
PHONE_PROBE=125 with_addresses '127.0.0.1 192.168.1.20' up
starts_without_phones
grep -Fq 'BunnyUI could not check whether this version is ready for phones' "$state/error"
PHONE_PROBE=125 with_addresses '127.0.0.1 192.168.1.21' up --phones 192.168.1.21
grep -Fq 'The BunnyUI image does not work on this computer, so phones stay off.' "$state/error"
if grep -Fq 'too old' "$state/error" || grep -q '^compose ' "$state/pulls"; then exit 1; fi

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
    refused_notes "can be from another installation, and would replace your data. Only if you know that it is from this one, and to return to the version and the data in it, run: $way $HOME/bunny-ui-backup.newer"
    if grep -Fq 'of the last backup' "$state/error"; then exit 1; fi
done
# This one does not say which version made it.
: > "$HOME/bunny-ui-backup.newer/version"
refused_notes "to return to the data in it, run: $way $HOME/bunny-ui-backup.newer/database.dump"
make_dump "$HOME/bunny-ui-backup.newer" 2026-01-02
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
rm "$notes"

# After the services started, a version that is gone from the registry leaves only the backup.
newest=registry.example/app@sha256:$(printf '%064d' 7)
printf 'format=1\nstage=3\napp=%s\nbackup=%s\n' "$newest" "$phone/elsewhere" > "$notes"
missing=$newest with_addresses '' up
grep -Fq "Docker could not get $newest" "$state/error"
grep -Fq "To return to the version and the data from before the update, run: $way $phone/elsewhere" "$state/error"
rm "$notes"

# A return that was cut off while the services started ends before an update looks for anything.
echo returned > "$phone/state/stopped"
with_addresses '' update
grep -Fq 'The version from before did not start, so BunnyUI did not look for a new one.' "$state/error"
if grep -q ':latest' "$state/pulls"; then exit 1; fi
rm "$phone/state/stopped"

# Git uses no folder of another account, unless the settings of the computer allow every folder.
GIT_CONFIG_NOSYSTEM=1 GIT_TEST_ASSUME_DIFFERENT_OWNER=1 with_addresses '' update
grep -Fq "The folder $phone/checkout belongs to another account, so Git does not use it. Nothing has changed." "$state/error"

# Only one installation at a time moves the files that two of them share, also when it goes on
# with a return. Without a note of the return, the files stay, because the installer from before
# would try the new version again. What Git leaves running gets no lock.
here=$(git -C "$phone/checkout" rev-parse HEAD)
echo newer > "$phone/checkout/deploy/newer"
git -C "$phone/checkout" add --all
git -C "$phone/checkout" -c user.name=Test -c user.email=test@example.invalid commit --quiet --message newer
returning() {
    printf 'format=1\nstage=2\napp=%s\nfrom=%s\ncommit=%s\n' "$newest" "$here" "$(git -C "$phone/checkout" rev-parse HEAD)" > "$notes"
}
returning
exec 7>"$phone/checkout/.git/bunny-ui.lock"
flock 7
with_addresses '' up
exec 7>&-
grep -Fq 'Another installation updates these files now.' "$state/error"
[[ -e $phone/checkout/deploy/newer ]]
cat > "$state/bin/mv" <<EOT
#!/usr/bin/env bash
[[ \${!#} != "$notes" ]] || exit 1
exec $(type -P mv) "\$@"
EOT
cat > "$state/bin/git" <<EOT
#!/usr/bin/env bash
if [[ /proc/self/fd/8 -ef "$phone/checkout/.git/bunny-ui.lock" || /proc/self/fd/9 -ef "$phone/state/install.lock" ]]; then
    echo "\$*" >> "$state/leaks"
fi
exec $(type -P git) "\$@"
EOT
chmod +x "$state/bin/mv" "$state/bin/git"
with_addresses '' up
[[ -e $phone/checkout/deploy/newer ]]
grep -Fq 'The files stay new.' "$state/error"
rm "$state/bin/mv"
with_addresses '' up
[[ ! -e $phone/checkout/deploy/newer ]]
[[ ! -e $state/leaks ]] || { cat "$state/leaks" >&2; exit 1; }
rm "$notes"

# The command for a local build works in a folder with spaces, too.
cp -R "$phone/checkout" "$phone/my files"
echo "app=$digest" > "$phone/state/installed"
if ADDRESSES='' ENGINE=amd64 MISSING='' FOREIGN='' PULLS="$state/pulls" PATH="$state/bin:$PATH" DOCKER_CONTEXT='' DOCKER_HOST='' \
    BUNNY_UI_STATE_DIR="$phone/state" "$phone/my files/deploy/compose.sh" update > "$state/error" 2>&1; then exit 1; fi
grep -Fq "run: git -C $phone/my\\ files pull && " "$state/error"
