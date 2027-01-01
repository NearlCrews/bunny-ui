#!/usr/bin/env bash
set -euo pipefail
umask 077

usage() {
    cat <<'EOT'
Usage: deploy/compose.sh [COMMAND]

  up [OPTIONS]        Get the newest release and start it. The default.
                        --usb        Find and use radios on a USB cable. Remembered.
                        --bluetooth  Find and use Bluetooth radios too. Remembered.
                        --build      Build this checkout instead.
  down                Stop BunnyUI and keep its data.
  backup [DIRECTORY]  Save the database in a new private directory.
  setup-token         Show the token that creates the owner account.
  ps, logs, config, exec  The same as with docker compose.
EOT
}

if [[ ${1:-} == --help || ${1:-} == -h ]]; then
    usage
    exit 0
fi

fail() {
    printf '%s\n' "$1" >&2
    exit 1
}

command=${1:-up}
if (( $# )); then shift; fi
build_checkout=false
usb=false
bluetooth=false
# Every option of the installer is read here. What follows goes to docker compose.
while (( $# )); do
    case "$command:$1" in
        up:--build) build_checkout=true ;;
        up:--usb) usb=true ;;
        up:--bluetooth) usb=true bluetooth=true ;;
        *) break ;;
    esac
    shift
done
if [[ $command == up ]]; then
    for argument in "$@"; do
        case "$argument" in
            --build | --usb | --bluetooth) fail "Put $argument directly after $command." ;;
        esac
    done
fi
[[ $build_checkout == false || -z ${BUNNY_UI_IMAGE:-} ]] || fail 'Use either BUNNY_UI_IMAGE or --build.'

deploy_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
root=$(dirname -- "$deploy_dir")
state=$(realpath -m -- "${BUNNY_UI_STATE_DIR:-${XDG_STATE_HOME:-$HOME/.local/state}/bunny-ui}")
state_hash=$(printf '%s' "$state" | sha256sum)
export BUNNY_UI_PROJECT="bunny-ui-${state_hash:0:12}"
BUNNY_UI_UID=$(id -u)
BUNNY_UI_GID=$(id -g)
export BUNNY_UI_UID BUNNY_UI_GID
export BUNNY_UI_SECRET_DIR="$state/secrets" BUNNY_UI_RUNTIME_DIR="$state/runtime"
export BUNNY_UI_FIXTURE_MODE=${BUNNY_UI_FIXTURE_MODE:-false}

# Two small files in the state directory remember what the person chose (settings) and
# which version made the data (installed). They hold NAME=value lines and never run as a script.
settings_names=(BUNNY_UI_APP_PORT BUNNY_UI_PUBLIC_ORIGIN BUNNY_UI_TRUSTED_PROXY_IPS)
declare -A settings=() installed=()

# The form that a value must have. An unknown name has none.
value_pattern() {
    case "$1" in
        BUNNY_UI_APP_PORT) printf '^[1-9][0-9]{0,4}$' ;;
        BUNNY_UI_PUBLIC_ORIGIN) printf '^https?://[][A-Za-z0-9.:-]+/?$' ;;
        BUNNY_UI_TRUSTED_PROXY_IPS) printf '^(host|[0-9A-Fa-f.:/, ]+)$' ;;
        commit) printf '^[0-9a-f]{40,64}$' ;;
        # A name with a digest, or the ID of a local build.
        app | publisher) printf '^([a-z0-9][A-Za-z0-9._:/-]*@)?sha256:[0-9a-f]{64}$' ;;
        *) return 1 ;;
    esac
}

read_values() { # FILE ARRAY
    local file=$1 name value pattern number=0
    local -n values=$2
    [[ -f $file ]] || return 0
    while IFS='=' read -r name value || [[ -n $name ]]; do
        number=$((number + 1))
        # A newer installer can know more names.
        pattern=$(value_pattern "$name") || continue
        [[ $value =~ $pattern ]] || fail "Line $number of $file is not valid. Correct or remove it."
        # shellcheck disable=SC2034 # It fills the array of the caller.
        values["$name"]=$value
    done < "$file"
}

write_values() { # FILE ARRAY
    local file=$1 name
    local -n entries=$2
    for name in "${!entries[@]}"; do
        printf '%s=%s\n' "$name" "${entries[$name]}"
    done | sort > "$file.new"
    mv -- "$file.new" "$file"
}

# The shell wins over a remembered value. An empty variable forgets it after the next start.
load_settings() {
    local name pattern
    read_values "$state/settings" settings
    for name in "${settings_names[@]}"; do
        if [[ ! -v $name ]]; then
            [[ -z ${settings[$name]:-} ]] || export "$name=${settings[$name]}"
        elif [[ -z ${!name} ]]; then
            unset "settings[$name]"
        else
            pattern=$(value_pattern "$name")
            [[ ${!name} =~ $pattern ]] || fail "The value of $name is not valid."
            settings[$name]=${!name}
        fi
    done
    if [[ ${BUNNY_UI_PUBLIC_ORIGIN:-} == https://* ]]; then
        export BUNNY_UI_ALLOW_INSECURE_HTTP=false
    fi
}

load_settings
read_values "$state/installed" installed
compose=(docker compose --project-name "$BUNNY_UI_PROJECT"
    --file "$deploy_dir/compose.yaml" --file "$deploy_dir/compose.install.yaml")

# The version stays the same until the person asks for another one.
choose_app() {
    if [[ $build_checkout == true ]]; then
        BUNNY_UI_INSTALL_IMAGE="bunny-ui-local:$BUNNY_UI_PROJECT"
    else
        BUNNY_UI_INSTALL_IMAGE=${BUNNY_UI_IMAGE:-${installed[app]:-ghcr.io/nearlcrews/bunny-ui:latest}}
    fi
    export BUNNY_UI_INSTALL_IMAGE
}

# A previous installation may already have names waiting for a publisher.
# Creating its private state directory records the operator's decision across restarts.
choose_publisher() {
    unset BUNNY_UI_INSTALL_PUBLISHER_IMAGE
    if [[ -d $BUNNY_UI_SECRET_DIR && ! -d $state/publisher && ${BUNNY_UI_ENABLE_PUBLISHER:-false} != true ]]; then
        return
    fi
    export BUNNY_UI_PUBLISHER_DIR="$state/publisher"
    local app_ref=$BUNNY_UI_INSTALL_IMAGE repo tag
    if [[ -n ${BUNNY_UI_PUBLISHER_IMAGE:-} ]]; then
        BUNNY_UI_INSTALL_PUBLISHER_IMAGE=$BUNNY_UI_PUBLISHER_IMAGE
    elif [[ $build_checkout == true ]]; then
        BUNNY_UI_INSTALL_PUBLISHER_IMAGE="bunny-ui-publisher-local:$BUNNY_UI_PROJECT"
    elif [[ $app_ref == "${installed[app]:-}" && -n ${installed[publisher]:-} ]]; then
        BUNNY_UI_INSTALL_PUBLISHER_IMAGE=${installed[publisher]}
    elif [[ $app_ref == *@* || $app_ref == sha256:* ]]; then
        fail 'Set BUNNY_UI_PUBLISHER_IMAGE to the matching publisher image when using an app digest.'
    else
        repo=$app_ref
        tag=latest
        if [[ ${app_ref##*/} == *:* ]]; then
            repo=${app_ref%:*}
            tag=${app_ref##*:}
        fi
        BUNNY_UI_INSTALL_PUBLISHER_IMAGE="$repo-publisher:$tag"
    fi
    export BUNNY_UI_INSTALL_PUBLISHER_IMAGE
    compose+=(--file "$deploy_dir/compose.publisher.yaml" --file "$deploy_dir/compose.install-publisher.yaml")
}

# These private directories record the choice to use the radios of this computer.
choose_radios() {
    [[ -d $state/finder ]] || return 0
    export BUNNY_UI_FINDER_DIR="$state/finder"
    # The group that may use serial ports has one of these names, depending on the system.
    local group
    group=$(getent group dialout || getent group uucp || printf '::%s' "$BUNNY_UI_GID")
    BUNNY_UI_SERIAL_GID=$(cut -d: -f3 <<< "$group")
    export BUNNY_UI_SERIAL_GID
    compose+=(--file "$deploy_dir/compose.radios.yaml" --file "$deploy_dir/compose.install-radios.yaml")
    if [[ -d $state/bluetooth ]]; then
        compose+=(--file "$deploy_dir/compose.bluetooth.yaml" --file "$deploy_dir/compose.radios-bluetooth.yaml")
    fi
}

# A proxy on this computer reaches the app from the gateway of its network. Docker can choose
# another address after a stop, so the word stays in the settings and the address does not.
find_proxy() {
    [[ ${settings[BUNNY_UI_TRUSTED_PROXY_IPS]:-} == host ]] || return 0
    local gateways
    gateways=$(docker network inspect "${BUNNY_UI_PROJECT}_web" \
        --format '{{range .IPAM.Config}}{{.Gateway}} {{end}}' 2>/dev/null) || gateways=
    read -ra gateways <<< "$gateways"
    BUNNY_UI_TRUSTED_PROXY_IPS=$(IFS=,; printf '%s' "${gateways[*]}")
    export BUNNY_UI_TRUSTED_PROXY_IPS
}

# Select the images, Compose files, and addresses of this installation.
configure() {
    choose_app
    choose_publisher
    choose_radios
    find_proxy
}

lock_installation() {
    mkdir -p -- "$state"
    [[ -O $state && $(stat -c %a -- "$state") == 700 ]] ||
        fail 'Use a private installation directory owned by this account.'
    exec 9>"$state/install.lock"
    flock 9
}

# Docker decides which images run here. The kernel can be 64-bit while the system and Docker are not.
choose_platform() {
    architecture=$(docker version --format '{{.Server.Arch}}')
    [[ $architecture == amd64 || $architecture == arm64 ]] ||
        fail 'BunnyUI needs a 64-bit system on an x86-64 or ARM computer. On a Raspberry Pi 4 or 5, install the 64-bit version of Raspberry Pi OS.'
    export DOCKER_DEFAULT_PLATFORM="linux/$architecture"
}

# Some versions of Docker accept an image for another processor, so look at what arrived.
pull() {
    local build='To build BunnyUI on this computer instead, run: ./deploy/compose.sh up --build'
    if ! docker pull "$1"; then
        [[ $architecture == arm64 ]] || exit 1
        fail "Docker could not get $1. If the lines above say that it has no ARM version, use a release after v0.1.6. $build"
    fi
    [[ $(docker image inspect --format '{{.Architecture}}' "$1") == "$architecture" ]] ||
        fail "$1 does not run on the processor of this computer. Releases up to v0.1.6 are only for x86-64. $build"
}

# A digest and a local build never change, so what is here already is right.
get_image() {
    if [[ $1 == *sha256:* ]] && docker image inspect "$1" > /dev/null 2>&1; then return; fi
    [[ $1 != sha256:* ]] || fail 'The local build of this installation is gone. Build it again with up --build.'
    pull "$1"
}

get_images() {
    if [[ $build_checkout == true ]]; then
        docker build --file "$deploy_dir/Dockerfile" \
            --tag "$BUNNY_UI_INSTALL_IMAGE" "$root"
    else
        get_image "$BUNNY_UI_INSTALL_IMAGE"
    fi
    [[ -n ${BUNNY_UI_INSTALL_PUBLISHER_IMAGE:-} ]] || return 0
    if [[ $build_checkout == false || -n ${BUNNY_UI_PUBLISHER_IMAGE:-} ]]; then
        get_image "$BUNNY_UI_INSTALL_PUBLISHER_IMAGE"
    else
        docker build --tag "$BUNNY_UI_INSTALL_PUBLISHER_IMAGE" "$root/publisher"
    fi
    mkdir -p -- "$BUNNY_UI_PUBLISHER_DIR"/{sockets,state}
}

make_secrets() {
    mkdir -p -- "$BUNNY_UI_RUNTIME_DIR"
    [[ ! -e $BUNNY_UI_SECRET_DIR ]] || return 0
    docker run --rm --interactive --network none --read-only \
        --cap-drop ALL --security-opt no-new-privileges \
        --user "$BUNNY_UI_UID:$BUNNY_UI_GID" \
        --mount "type=bind,source=$state,target=/state" \
        --entrypoint python "$BUNNY_UI_INSTALL_IMAGE" \
        - /state "$BUNNY_UI_FIXTURE_MODE" < "$deploy_dir/secret_files.py"
}

start() {
    # A new installation has no network yet, and a proxy needs its address.
    if [[ ${settings[BUNNY_UI_TRUSTED_PROXY_IPS]:-} == host && -z $BUNNY_UI_TRUSTED_PROXY_IPS ]]; then
        "${compose[@]}" create --no-build app
        find_proxy
    fi
    "${compose[@]}" up --detach --no-build --wait --wait-timeout 120 "$@" ||
        fail 'BunnyUI did not start. The lines above say why. If its port is already taken, set another one, such as BUNNY_UI_APP_PORT=4190, and start again.'
}

# Name an image so that it can be found again: by its digest, or by its ID for a local build.
image_name() {
    local repo=${1%@*} names name
    if [[ ${repo##*/} == *:* ]]; then repo=${repo%:*}; fi
    names=$(docker image inspect --format '{{.Id}}{{range .RepoDigests}} {{.}}{{end}}' "$1")
    for name in $names; do
        if [[ $name == "$repo@"* && $repo != *-local ]]; then
            printf '%s' "$name"
            return
        fi
    done
    printf '%s' "${names%% *}"
}

# Record the version after a healthy start. The commit counts only without local changes.
record_installed() {
    local app publisher='' commit=''
    app=$(image_name "$BUNNY_UI_INSTALL_IMAGE")
    if [[ -n ${BUNNY_UI_INSTALL_PUBLISHER_IMAGE:-} ]]; then
        publisher=$(image_name "$BUNNY_UI_INSTALL_PUBLISHER_IMAGE")
    fi
    if [[ $app == "${installed[app]:-}" && $build_checkout == false ]]; then
        commit=${installed[commit]:-}
    elif git -C "$root" diff --quiet HEAD -- 2>/dev/null; then
        commit=$(git -C "$root" rev-parse HEAD 2>/dev/null) || commit=
    fi
    installed=([app]=$app)
    [[ -z $publisher ]] || installed[publisher]=$publisher
    [[ -z $commit ]] || installed[commit]=$commit
    write_values "$state/installed" installed
}

# Whether nobody has created the owner account yet.
needs_owner() {
    [[ $("${compose[@]}" exec -T database psql -U bunnyui -d bunnyui -Atc \
        'SELECT count(*) FROM auth_owner' 2>/dev/null) == 0 ]]
}

# Every command that contacts an engine must use this installation's local host.
case "$command" in
    up | down | backup | ps | logs | exec)
        endpoint=${DOCKER_HOST:-}
        if [[ -z $endpoint || -n ${DOCKER_CONTEXT:-} ]]; then
            endpoint=$(docker context inspect --format '{{.Endpoints.docker.Host}}')
        fi
        [[ $endpoint == unix://* ]] || fail 'Run the installer on the host of the local Docker Engine.'
        ;;
esac

case "$command" in
    up)
        (( BUNNY_UI_UID != 0 )) || fail 'Run the installer from a regular account with Docker access.'
        [[ $BUNNY_UI_FIXTURE_MODE == false || $BUNNY_UI_FIXTURE_MODE == true ]] ||
            fail 'BUNNY_UI_FIXTURE_MODE must be true or false.'
        choose_platform
        lock_installation
        if [[ -e $BUNNY_UI_SECRET_DIR ]]; then
            mode="$BUNNY_UI_SECRET_DIR/fixture_mode"
            [[ -f $mode && $(<"$mode") == "$BUNNY_UI_FIXTURE_MODE" ]] ||
                fail 'Use the original fixture mode or choose a new installation directory.'
        fi
        if [[ $bluetooth == true && ! -S /run/dbus/system_bus_socket ]]; then
            fail 'This computer has no Bluetooth service. Install and start BlueZ, and then try again.'
        fi
        [[ $usb == false ]] || mkdir -p -- "$state/finder"
        [[ $bluetooth == false ]] || mkdir -p -- "$state/bluetooth"
        configure
        get_images
        make_secrets
        start "$@"
        if (( ${#settings[@]} )) || [[ -e $state/settings ]]; then
            write_values "$state/settings" settings
        fi
        record_installed
        printf 'BunnyUI is ready at %s\n' "${BUNNY_UI_PUBLIC_ORIGIN:-http://127.0.0.1:${BUNNY_UI_APP_PORT:-4180}}"
        if needs_owner; then
            printf 'To create your owner account, use this setup token: %s\n' \
                "$(<"$BUNNY_UI_SECRET_DIR/setup_token")"
        fi
        ;;
    backup)
        configure
        backup=$(mktemp -d "${1:-$HOME}/bunny-ui-backup.XXXXXXXX")
        # These tables hold text that waits to be sent, and states that only matter now.
        "${compose[@]}" exec -T database pg_dump -U bunnyui -d bunnyui \
            --schema=public --format=custom --no-owner --no-acl \
            --exclude-table-data=public.rule_message_input \
            --exclude-table-data=public.message_input \
            --exclude-table-data=public.radio_command_text \
            --exclude-table-data=public.virtual_node_status \
            --exclude-table-data=public.publication_status \
            --exclude-table-data=public.radio_check \
            > "$backup/database.dump.partial" || {
                rm -rf -- "$backup"
                fail 'The backup failed. Is BunnyUI running?'
            }
        mv -- "$backup/database.dump.partial" "$backup/database.dump"
        printf 'Saved %s\n' "$backup/database.dump"
        ;;
    setup-token)
        cat -- "$BUNNY_UI_SECRET_DIR/setup_token"
        ;;
    down)
        [[ -d $state ]] || exit 0
        lock_installation
        configure
        exec "${compose[@]}" down "$@"
        ;;
    ps | logs | config | exec)
        configure
        exec "${compose[@]}" "$command" "$@"
        ;;
    *)
        usage
        exit 2
        ;;
esac
