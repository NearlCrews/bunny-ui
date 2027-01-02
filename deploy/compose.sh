#!/usr/bin/env bash
set -euo pipefail
umask 077
# The variables that the person gave, before the installer adds its own and runs itself again.
if [[ ! -v BUNNY_UI_GIVEN_NAMES ]]; then
    BUNNY_UI_GIVEN_NAMES=$(compgen -e BUNNY_UI_ | tr '\n' ' ') || true
    export BUNNY_UI_GIVEN_NAMES
fi

usage() {
    cat <<'EOT'
Usage: deploy/compose.sh [COMMAND]

  up [OPTIONS]        Start BunnyUI. The first start gets the newest release. The default.
                        --usb        Find radios on USB cables and in your home network.
                                     A new installation does. Remembered.
                        --bluetooth  Find Bluetooth radios too. Remembered.
                        --no-usb     Look for no radios, and open no USB port. Remembered.
                        --tailscale [NAME]
                                     Give BunnyUI an address in your Tailscale network, by
                                     default with the name bunnyui. Prints a link to approve it.
                        --build      Build this checkout instead.
                        --update-button [off]
                                     Let an administrator start "update" from the web page.
                                     Remembered.
  update              Get the newest release and start it. If that fails, BunnyUI returns to
                      the version and the data from before.
  down                Stop BunnyUI and keep its data.
  backup [DIRECTORY]  Save the database and its version in a new private directory.
  restore BACKUP      Return to the data and the version in a backup directory.
                      With a database.dump file, return to the data only.
                        --no-backup  Do not save the present data first.
  setup-token         Show the token that creates the owner account.
  ps, logs, config, exec  The same as with docker compose.
EOT
}

if [[ ${1:-} == --help || ${1:-} == -h ]]; then
    usage
    exit 0
fi

# A program that runs the installer can name a file for its result: the reason of a failure,
# and the command that returns to the version from before.
report() { # NAME VALUE
    [[ -z ${BUNNY_UI_REPORT:-} ]] || printf '%s=%s\n' "$1" "$2" >> "$BUNNY_UI_REPORT" || true
}

explained=false
fail() {
    printf '%s\n' "$1" >&2 || true
    report reason "$1"
    explained=true
    exit 1
}

command=${1:-up}
if (( $# )); then shift; fi
arguments=("$@")
build_checkout=false
update_button=
tailscale=false
tailscale_name=
usb=false
bluetooth=false
no_usb=false
new=false
save_first=true
# Whether this start finishes an update.
finishing=false
# Every option of the installer is read here. What follows goes to docker compose.
while (( $# )); do
    case "$command:$1" in
        up:--build) build_checkout=true ;;
        up:--usb) usb=true ;;
        up:--bluetooth) usb=true bluetooth=true ;;
        up:--update-button)
            update_button=on
            if [[ ${2:-} == off ]]; then update_button=off; shift; fi
            ;;
        up:--tailscale)
            tailscale=true
            if [[ -n ${2:-} && $2 != -* ]]; then tailscale_name=${2,,}; shift; fi
            ;;
        up:--no-usb) no_usb=true ;;
        restore:--no-backup) save_first=false ;;
        *) break ;;
    esac
    shift
done
if [[ $command == up ]]; then
    for argument in "$@"; do
        case "$argument" in
            --build | --usb | --bluetooth | --no-usb | --tailscale | --update-button) fail "Put $argument directly after $command." ;;
        esac
    done
fi
[[ $no_usb == false || $usb == false ]] || fail 'Use --no-usb without --usb and --bluetooth.'
[[ -z $tailscale_name || $tailscale_name =~ ^[a-z0-9]([a-z0-9-]{0,38}[a-z0-9])?$ ]] ||
    fail 'Use 1 to 40 letters, digits, and hyphens as the name for Tailscale. Start and end with a letter or digit.'
[[ $tailscale == false || ${BUNNY_UI_FIXTURE_MODE:-false} != true ]] || fail 'Use --tailscale without fictional data.'
[[ $build_checkout == false || -z ${BUNNY_UI_IMAGE:-} ]] || fail 'Use either BUNNY_UI_IMAGE or --build.'

deploy_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
root=$(dirname -- "$deploy_dir")
state=$(realpath -m -- "${BUNNY_UI_STATE_DIR:-${XDG_STATE_HOME:-$HOME/.local/state}/bunny-ui}")
state_hash=$(printf '%s' "$state" | sha256sum)
# How a person runs this installer again, for the commands in messages.
self=./deploy/compose.sh
if [[ $state != "${XDG_STATE_HOME:-$HOME/.local/state}/bunny-ui" && -n ${BUNNY_UI_STATE_DIR:-} ]]; then printf -v self 'BUNNY_UI_STATE_DIR=%q %s' "$state" "$self"; fi
export BUNNY_UI_PROJECT="bunny-ui-${state_hash:0:12}"
BUNNY_UI_UID=$(id -u)
BUNNY_UI_GID=$(id -g)
export BUNNY_UI_UID BUNNY_UI_GID
export BUNNY_UI_SECRET_DIR="$state/secrets" BUNNY_UI_RUNTIME_DIR="$state/runtime"
export BUNNY_UI_FIXTURE_MODE=${BUNNY_UI_FIXTURE_MODE:-false}

# Two small files in the state directory remember what the person chose (settings) and
# which version made the data (installed). They hold NAME=value lines and never run as a script.
settings_names=(BUNNY_UI_APP_PORT BUNNY_UI_PUBLIC_ORIGIN BUNNY_UI_TRUSTED_PROXY_IPS
    BUNNY_UI_OBSERVATION_FINGERPRINT_KEY_ID)
# The others hold the version of the containers, of a backup, and from before this start.
declare -A settings=() installed=() running=() version=() previous=() pending=() journal=()

# An update writes its state to $state/update, holds the lock as file 9, and then runs "up" of the
# new files without options. That is a contract between an old installer and a newer one:
#   format=1    This number. A newer installer that does not know it changes nothing.
#   stage=0     Services may be stopped, and nothing else has changed.
#   stage=1     Start the version in app and publisher. The files move from commit "from" to
#               "commit", if these are given. The backup was made before any change.
#   stage=3     The new installer writes this before it starts anything besides the app. Until
#               then, nothing was received or sent, and the old installer can return.
# The new installer removes the file when everything is healthy.
update_format=1

# The form that a value must have. An unknown name has none.
value_pattern() {
    case "$1" in
        BUNNY_UI_APP_PORT) printf '^[1-9][0-9]{0,4}$' ;;
        BUNNY_UI_PUBLIC_ORIGIN) printf '^https?://[][A-Za-z0-9.:-]+/?$' ;;
        BUNNY_UI_TRUSTED_PROXY_IPS) printf '^(host|[0-9A-Fa-f.:/, ]+)$' ;;
        BUNNY_UI_OBSERVATION_FINGERPRINT_KEY_ID) printf '^[A-Za-z0-9._:-]{1,128}$' ;;
        commit | from) printf '^[0-9a-f]{40,64}$' ;;
        format) printf '^[0-9]{1,4}$' ;;
        update_button) printf '^on$' ;;
        stage) printf '^[013]$' ;;
        # A name with a digest, or the ID of a local build.
        app | publisher) printf '^([a-z0-9][A-Za-z0-9._:/-]*@)?sha256:[0-9a-f]{64}$' ;;
        source | backup) printf '^/[^[:cntrl:]]+$' ;;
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

# The file is replaced as a whole, also if the power fails.
write_values() { # FILE ARRAY
    local file=$1 name
    local -n entries=$2
    for name in "${!entries[@]}"; do
        printf '%s=%s\n' "$name" "${entries[$name]}"
    done | sort > "$file.new" && sync -- "$file.new" && mv -- "$file.new" "$file" &&
        sync -- "$(dirname -- "$file")"
}

copy_values() { # FROM TO
    local name
    local -n from=$1 to=$2
    to=()
    # shellcheck disable=SC2034 # It fills the array of the caller.
    for name in "${!from[@]}"; do to["$name"]=${from[$name]}; done
}

# The shell wins over a remembered value. An empty variable forgets it after the next start.
load_settings() {
    local name pattern given=()
    # The installer runs itself again with the variables that the person gave, and no others.
    again=(env)
    for name in "${settings_names[@]}" BUNNY_UI_ALLOW_INSECURE_HTTP; do
        if [[ -v $name ]]; then given+=("$name=${!name}"); else again+=(-u "$name"); fi
    done
    again+=("${given[@]}" "$BASH" "$deploy_dir/compose.sh")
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
    protect_origin
}

protect_origin() {
    if [[ ${BUNNY_UI_PUBLIC_ORIGIN:-} == https://* ]]; then
        export BUNNY_UI_ALLOW_INSECURE_HTTP=false
    fi
}

service_container() { # SERVICE
    docker ps --all --quiet --filter "label=com.docker.compose.project=$BUNNY_UI_PROJECT" \
        --filter "label=com.docker.compose.service=$1" --filter 'label=com.docker.compose.oneoff=False' | sed -n 1p
}

# Older installers did not remember the settings, so take them from the containers that they made.
adopt_settings() {
    [[ ! -e $state/settings ]] || return 0
    local service container variables='' name value port='' pattern
    for service in app connectors; do
        container=$(service_container "$service")
        [[ -n $container ]] || continue
        variables+=$(docker inspect --format '{{range .Config.Env}}{{println .}}{{end}}' "$container")$'\n'
        [[ $service != app ]] || port=$(docker inspect --format \
            '{{range .HostConfig.PortBindings}}{{range .}}{{.HostPort}}{{end}}{{end}}' "$container")
    done
    for name in "${settings_names[@]}"; do
        value=$(sed -n "/^$name=/{s///p;q}" <<< "$variables")
        [[ $name != BUNNY_UI_APP_PORT ]] || value=$port
        # What a start without settings uses needs no line.
        case "$value" in '' | 4180 | observation-v1 | "http://127.0.0.1:$port") continue ;; esac
        pattern=$(value_pattern "$name")
        if [[ ! -v $name && $value =~ $pattern ]]; then
            settings[$name]=$value
            export "$name=$value"
        fi
    done
    protect_origin
}

load_settings
read_values "$state/installed" installed
# shellcheck source=deploy/update-button.sh
source "$deploy_dir/update-button.sh"
button=${settings[update_button]:+true}

# The version stays the same until the person asks for another one.
choose_app() {
    if [[ $build_checkout == true ]]; then
        BUNNY_UI_INSTALL_IMAGE="bunny-ui-local:$BUNNY_UI_PROJECT"
    else
        BUNNY_UI_INSTALL_IMAGE=${BUNNY_UI_IMAGE:-${installed[app]:-ghcr.io/nearlcrews/bunny-ui:latest}}
    fi
    export BUNNY_UI_INSTALL_IMAGE
}

# The publisher image has the name of the app image, with an addition.
publisher_name() { # APP_IMAGE
    local repo=$1 tag=latest
    if [[ $1 == *@* ]]; then
        repo=${1%@*}
        tag=$(image_label "$1" version)
        [[ -n $tag ]] || return 1
    elif [[ $1 == sha256:* ]]; then
        return 1
    fi
    if [[ ${repo##*/} == *:* ]]; then
        [[ $1 == *@* ]] || tag=${repo##*:}
        repo=${repo%:*}
    fi
    printf '%s-publisher:%s' "$repo" "$tag"
}

image_label() { # IMAGE NAME
    docker image inspect --format "{{index .Config.Labels \"org.opencontainers.image.$2\"}}" "$1" 2>/dev/null || true
}

# A previous installation may already have names waiting for a publisher.
# Creating its private state directory records the operator's decision across restarts.
choose_publisher() {
    unset BUNNY_UI_INSTALL_PUBLISHER_IMAGE
    if [[ -d $BUNNY_UI_SECRET_DIR && ! -d $state/publisher && $tailscale == false &&
        ${BUNNY_UI_ENABLE_PUBLISHER:-false} != true ]]; then
        return
    fi
    export BUNNY_UI_PUBLISHER_DIR="$state/publisher"
    if [[ -n ${BUNNY_UI_PUBLISHER_IMAGE:-} ]]; then
        BUNNY_UI_INSTALL_PUBLISHER_IMAGE=$BUNNY_UI_PUBLISHER_IMAGE
    elif [[ $build_checkout == true ]]; then
        BUNNY_UI_INSTALL_PUBLISHER_IMAGE="bunny-ui-publisher-local:$BUNNY_UI_PROJECT"
    elif [[ $BUNNY_UI_INSTALL_IMAGE == "${installed[app]:-}" && -n ${installed[publisher]:-} ]]; then
        BUNNY_UI_INSTALL_PUBLISHER_IMAGE=${installed[publisher]}
    else
        BUNNY_UI_INSTALL_PUBLISHER_IMAGE=$(publisher_name "$BUNNY_UI_INSTALL_IMAGE") ||
            fail 'Set BUNNY_UI_PUBLISHER_IMAGE to the matching publisher image when using an app digest.'
    fi
    export BUNNY_UI_INSTALL_PUBLISHER_IMAGE
    compose+=(--file "$deploy_dir/compose.publisher.yaml" --file "$deploy_dir/compose.install-publisher.yaml")
}

# Keep the choice at once, because a first start can fail and is then repeated.
# A new installation looks for radios, and an earlier one changes only on request.
remember_radios() {
    local finder
    if [[ $no_usb == true ]]; then
        : > "$state/no-usb"
        rm -rf -- "$state/bluetooth"
        finder=$(docker ps --all --quiet --filter "label=com.docker.compose.project=$BUNNY_UI_PROJECT" \
            --filter label=com.docker.compose.service=finder)
        [[ -z $finder ]] || docker rm --force "$finder" > /dev/null
    elif [[ $usb == true ]]; then
        rm -f -- "$state/no-usb"
        mkdir -p -- "$state/finder"
        [[ $bluetooth == false ]] || mkdir -p -- "$state/bluetooth"
    elif [[ $new == true && ! -e $state/no-usb ]]; then
        mkdir -p -- "$state/finder"
    fi
}

serial_group() {
    getent group dialout || getent group uucp
}

# These private directories record the choice to use the radios of this computer.
choose_radios() {
    [[ -d $state/finder && ! -e $state/no-usb ]] || return 0
    export BUNNY_UI_FINDER_DIR="$state/finder"
    # The finder has another user and the same group, also in an earlier installation.
    chmod 770 -- "$state/finder"
    # The group that may use serial ports has one of these names, depending on the system.
    local group
    group=$(serial_group || printf '::%s' "$BUNNY_UI_GID")
    BUNNY_UI_SERIAL_GID=$(cut -d: -f3 <<< "$group")
    export BUNNY_UI_SERIAL_GID
    compose+=(--file "$deploy_dir/compose.radios.yaml" --file "$deploy_dir/compose.install-radios.yaml")
    if [[ -d $state/bluetooth ]]; then
        compose+=(--file "$deploy_dir/compose.bluetooth.yaml" --file "$deploy_dir/compose.radios-bluetooth.yaml")
    fi
}

# The page shows how to update this installation, and can have a button that does it.
choose_update() {
    local action='update'
    if [[ $build_checkout == true || $BUNNY_UI_INSTALL_IMAGE == sha256:* ]]; then action='up --build'; fi
    printf -v BUNNY_UI_UPDATE_COMMAND 'cd %q && %s%s %s' "$root" \
        "$([[ $action == update ]] || printf 'git pull && ')" "$self" "$action"
    export BUNNY_UI_UPDATE_COMMAND
    [[ $button == true && -d $button_dir ]] || return 0
    export BUNNY_UI_UPDATER_DIR=$button_dir BUNNY_UI_UPDATE_LOG=$state/update.log
    compose+=(--file "$deploy_dir/compose.updater.yaml")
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
    compose=(docker compose --project-name "$BUNNY_UI_PROJECT"
        --file "$deploy_dir/compose.yaml" --file "$deploy_dir/compose.install.yaml")
    choose_app
    choose_publisher
    choose_radios
    choose_update
    find_proxy
}

# What this process read before it had the lock can be old: the settings, the version, and its own
# script, which an update replaces. So begin again with the lock, which the new process keeps.
lock_installation() { # [OPTION OF FLOCK]
    mkdir -p -- "$state"
    [[ -O $state && $(stat -c %a -- "$state") == 700 ]] ||
        fail 'Use a private installation directory owned by this account.'
    if [[ /proc/self/fd/9 -ef $state/install.lock ]]; then
        flock "$@" 9
        return
    fi
    exec 9>"$state/install.lock"
    flock "$@" 9 || return 1
    exec "${again[@]}" "$command" "${arguments[@]}"
}

# Docker decides which images run here. The kernel can be 64-bit while the system and Docker are not.
choose_platform() {
    architecture=$(docker version --format '{{.Server.Arch}}') ||
        fail 'Docker does not answer. Nothing has changed. Is it running, and may this account use it?'
    [[ $architecture == amd64 || $architecture == arm64 ]] ||
        fail 'BunnyUI needs a 64-bit system on an x86-64 or ARM computer. On a Raspberry Pi 4 or 5, install the 64-bit version of Raspberry Pi OS.'
    export DOCKER_DEFAULT_PLATFORM="linux/$architecture"
}

# Some versions of Docker accept an image for another processor, so look at what arrived.
pull() {
    local build='To build BunnyUI on this computer instead, run: ./deploy/compose.sh up --build'
    if ! docker pull "$1"; then
        [[ $architecture == arm64 ]] || fail "Docker could not get $1. The lines above say why."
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

# Docker deletes an image when its last name moves to another one, such as "latest" at a download.
# Give the version that made the data a name of its own, so that a return needs no network.
keep_images() {
    local service image
    for service in app publisher; do
        image=${installed[$service]:-${running[$service]:-}}
        case "$image" in
            '') ;;
            # Only the last local build stays, because people can build often.
            sha256:*) docker tag "$image" "bunny-ui-$service-kept:$BUNNY_UI_PROJECT" 2>/dev/null || true ;;
            *) docker tag "$image" "${image%@*}:kept-$(cut -c 8-19 <<< "${image##*@}")" 2>/dev/null || true ;;
        esac
    done
}

# Every version since this change of the database has the address in Tailscale.
tailscale_schema=20270101_36
get_images() {
    keep_images
    if [[ $build_checkout == true ]]; then
        docker build --file "$deploy_dir/Dockerfile" \
            --tag "$BUNNY_UI_INSTALL_IMAGE" "$root"
    else
        get_image "$BUNNY_UI_INSTALL_IMAGE"
    fi
    [[ -n ${BUNNY_UI_INSTALL_PUBLISHER_IMAGE:-} ]] || return 0
    # Check this before the publisher gets its directory, which turns it on for good.
    if [[ $tailscale == true ]] &&
        ! grep -Fxq -- "$tailscale_schema" <<< "$(image_facts "$BUNNY_UI_INSTALL_IMAGE")"; then
        fail "The installed version cannot do this yet. Nothing has changed. First run: $self update"
    fi
    if [[ $build_checkout == false || -n ${BUNNY_UI_PUBLISHER_IMAGE:-} ]]; then
        get_image "$BUNNY_UI_INSTALL_PUBLISHER_IMAGE"
    else
        docker build --tag "$BUNNY_UI_INSTALL_PUBLISHER_IMAGE" "$root/publisher"
    fi
    mkdir -p -- "$BUNNY_UI_PUBLISHER_DIR"/{sockets,state,web}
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

# Name an image so that it can be found again: by its digest, or by its ID for a local build.
image_name() { # REFERENCE [ID]
    local repo=${1%@*} names name
    if [[ ${repo##*/} == *:* ]]; then repo=${repo%:*}; fi
    names=$(docker image inspect --format '{{.Id}}{{range .RepoDigests}} {{.}}{{end}}' "${2:-$1}") || return 1
    for name in $names; do
        if [[ $name == "$repo@"* && $repo != *-local ]]; then
            printf '%s' "$name"
            return
        fi
    done
    printf '%s' "${names%% *}"
}

# Note the version of the existing containers before a download or a build moves its name.
note_running() {
    local service container details reference image name
    for service in app publisher; do
        container=$(service_container "$service")
        [[ -n $container ]] || continue
        details=$(docker inspect --format '{{.Config.Image}} {{.Image}}' "$container")
        read -r reference image <<< "$details"
        name=$(image_name "$reference" "$image" 2>/dev/null) || continue
        # Another download can take the digest from an image that is still in use.
        if [[ $name == sha256:* && $reference != *-local:* && $reference != sha256:* ]]; then
            reference=${reference%@*}
            if [[ ${reference##*/} == *:* ]]; then reference=${reference%:*}; fi
            if docker pull --quiet "$reference@$name" > /dev/null 2>&1; then name=$reference@$name; fi
        fi
        running[$service]=$name
    done
}

# Print the version of the evidence that an image derives, and the database schemas that it knows,
# with the newest one first.
image_facts() { # IMAGE
    docker run --rm --network none --read-only --cap-drop ALL --security-opt no-new-privileges \
        --entrypoint python "$1" -c '
from alembic.script import ScriptDirectory

try:
    from bunnyui.storage.evidence_tables import EVIDENCE_VERSION
except ImportError:
    EVIDENCE_VERSION = 0
print(EVIDENCE_VERSION)
for item in ScriptDirectory("/app/backend/migrations").walk_revisions():
    print(item.revision)'
}

# This runs in a subshell, because an image that is gone stops it.
knows_schema() ( # IMAGE SCHEMA
    BUNNY_UI_REPORT=
    get_image "$1" > /dev/null 2>&1
    facts=$(image_facts "$1") && grep -Fxq -- "$2" <<< "$facts"
)

start_database() {
    "${compose[@]}" up --detach --no-build --wait --wait-timeout 120 database
}

query() {
    "${compose[@]}" exec -T database psql -U bunnyui -d bunnyui --no-psqlrc -Atc "$1"
}

# Read the schema of the present data, and the version and state of its evidence. A new
# database has none.
read_data_state() {
    local table
    schema='' evidence=''
    table=$(query "SELECT to_regclass('public.alembic_version')") || return 1
    [[ -n $table ]] || return 0
    schema=$(query 'SELECT version_num FROM public.alembic_version') || return 1
    table=$(query "SELECT to_regclass('public.evidence_state')") || return 1
    [[ -n $table ]] || return 0
    evidence=$(query 'SELECT version, ready FROM public.evidence_state WHERE id = 1')
}

# Whether a version changes the data before it can start: its schema, or its evidence.
is_change_due() { # FACTS
    local facts
    mapfile -t facts <<< "$1"
    [[ $schema != "${facts[1]}" || $evidence != "${facts[0]}|t" ]]
}

# Find the version that can read the present data. The one from before this command comes first,
# because a restore has already chosen another one.
find_version() { # SCHEMA
    local name
    version=()
    for name in previous installed running; do
        local -n known=$name
        if [[ -n ${known[app]:-} ]] && knows_schema "${known[app]}" "$1"; then
            copy_values "$name" version
            return
        fi
    done
}

# These tables hold text that waits to be sent, and states that only matter now.
transient_tables=(
    --exclude-table-data=public.rule_message_input
    --exclude-table-data=public.message_input
    --exclude-table-data=public.radio_command_text
    --exclude-table-data=public.virtual_node_status
    --exclude-table-data=public.publication_status
    --exclude-table-data=public.web_name_status
    --exclude-table-data=public.radio_check
)

# Save the database, and read the whole file again. A list of its contents would not show that
# the end is missing.
dump_database() { # FILE SCHEMA [OPTION OF PG_DUMP...]
    local file=$1 schema=$2
    shift 2
    "${compose[@]}" exec -T database pg_dump -U bunnyui -d bunnyui \
        --schema=public --format=custom --no-owner --no-acl "$@" > "$file.partial" &&
        sync -- "$file.partial" &&
        "${compose[@]}" exec -T database pg_restore --file=/dev/null < "$file.partial" &&
        [[ $(archive_schema "$file.partial") == "$schema" ]] &&
        mv -- "$file.partial" "$file" && sync -- "$(dirname -- "$file")"
}

# Save the database and the version that made it. This sets backup_dir, or returns 1.
make_backup() { # PARENT SCHEMA
    backup_dir=$(mktemp -d -- "$1/bunny-ui-backup.XXXXXXXX") || return 1
    find_version "$2"
    if ! write_values "$backup_dir/version" version ||
        ! dump_database "$backup_dir/database.dump" "$2" "${transient_tables[@]}"; then
        rm -rf -- "$backup_dir"
        return 1
    fi
    backup_dir=$(realpath -- "$backup_dir")
    printf 'Saved %s\n' "$backup_dir" || true
    [[ -n ${version[app]:-} ]] ||
        printf 'This backup does not say which version made it. It can return the data, but not the version.\n'
}

# A backup with a version can undo the next change. Any other leaves the one before in place.
remember_backup() {
    [[ -z ${version[app]:-} ]] || printf '%s\n' "$backup_dir" > "$state/last-backup"
}

# The command that restores a backup directory. Without a known version, it returns the data.
restore_command() { # DIRECTORY
    local target=$1
    grep -sq '^app=' "$target/version" || target+=/database.dump
    printf '%s restore %q' "$self" "$target"
}

# The command that starts the version from before, without a change of the data.
start_command() {
    printf 'BUNNY_UI_IMAGE=%q ' "${previous[app]}"
    if [[ -n ${BUNNY_UI_INSTALL_PUBLISHER_IMAGE:-} ]]; then
        printf 'BUNNY_UI_PUBLISHER_IMAGE=%q ' "${previous[publisher]:-$BUNNY_UI_INSTALL_PUBLISHER_IMAGE}"
    fi
    printf '%s up' "$self"
}

# Set back to the one command that returns to the version from before, if there is one.
way_back() {
    back=
    read_data_state 2>/dev/null || return 1
    if [[ -n ${previous[app]:-} ]] && knows_schema "${previous[app]}" "$schema"; then
        back=$(start_command)
    elif [[ -s $state/last-backup ]]; then
        back=$(restore_command "$(<"$state/last-backup")")
    else
        return 1
    fi
    report back "$back"
}

# Whether this start chose another version than the one before.
is_other_version() {
    [[ -n ${previous[app]:-} && $(image_name "$BUNNY_UI_INSTALL_IMAGE") != "${previous[app]}" ]]
}

# Refuse to start a version on data that it cannot read.
reject_older_image() {
    if [[ -n ${BUNNY_UI_IMAGE:-} || $build_checkout == true ]]; then
        fail 'This data is from a newer version of BunnyUI than the one that you chose. Nothing has changed.'
    fi
    if [[ -s $state/last-backup ]]; then
        way_back
        printf 'To return to the version and the data from before, run: %s\n' "$back" >&2
    fi
    if [[ -z ${installed[app]:-} ]]; then
        printf 'If you built BunnyUI from this checkout, run: %s up --build\n' "$self" >&2
    fi
    fail "This data is from a newer version of BunnyUI. To continue with the newest version, run: $self update"
}

# A job that ran out of time, or whose installer was killed, does not end by itself.
remove_jobs() {
    local jobs
    jobs=$(docker ps --all --quiet --filter "label=com.docker.compose.project=$BUNNY_UI_PROJECT" \
        --filter 'label=com.docker.compose.oneoff=True') || return 1
    # shellcheck disable=SC2086 # One ID on each line.
    [[ -z $jobs ]] || docker rm --force $jobs > /dev/null
}

# Run a one-off job of the migration account. A long migration is not a failed start.
run_job() { # JOB
    timeout --foreground 1800 "${compose[@]}" run --rm --no-deps -T migrate "$1" < /dev/null && return
    remove_jobs
    return 1
}

running_services() {
    docker ps --quiet --filter "label=com.docker.compose.project=$BUNNY_UI_PROJECT" \
        --filter 'label=com.docker.compose.oneoff=False'
}

# Stop everything that can use the database. Services of a newer version count too, so this
# does not ask the Compose files.
stop_all() {
    local list container service containers=()
    list=$(docker ps --no-trunc --filter "label=com.docker.compose.project=$BUNNY_UI_PROJECT" \
        --format '{{.ID}} {{.Label "com.docker.compose.service"}}') || return 1
    while read -r container service; do
        [[ -z $container || $service == database ]] || containers+=("$container")
    done <<< "$list"
    if (( ${#containers[@]} )); then
        docker stop -t 35 "${containers[@]}" > /dev/null || return 1
    fi
    remove_jobs
}

# The server can still work on the last statement of a program that is gone.
end_sessions() {
    query "SELECT count(pg_terminate_backend(pid)) FROM pg_stat_activity
        WHERE datname = current_database() AND pid <> pg_backend_pid()" > /dev/null
}

# Whether a container is still getting ready, and none has stopped or started again.
is_getting_ready() {
    local list container details status health count ready=1
    list=$(docker ps --all --quiet --filter "label=com.docker.compose.project=$BUNNY_UI_PROJECT" \
        --filter 'label=com.docker.compose.oneoff=False') || return 1
    while read -r container; do
        [[ -n $container ]] || continue
        details=$(docker inspect --format \
            '{{.State.Status}} {{.RestartCount}} {{if .State.Health}}{{.State.Health.Status}}{{end}}' "$container") || return 1
        read -r status count health <<< "$details"
        case "$status $count $health" in
            exited\ * | running\ *\ healthy | 'running 0 ') ;;
            'running 0 starting' | 'running 0 unhealthy') ready=0 ;;
            *) return 1 ;;
        esac
    done <<< "$list"
    return "$ready"
}

# A slow computer gets five minutes, as long as the containers keep running.
up_and_wait() {
    local end=$((SECONDS + 300))
    until "${compose[@]}" up --detach --no-build --wait --wait-timeout 120 "$@"; do
        (( SECONDS < end )) && is_getting_ready || return 1
        sleep 5
    done
}

# Start the app alone. Only when it works, start what receives and sends.
start_services() {
    # A new installation has no network yet, and a proxy needs its address.
    if [[ ${settings[BUNNY_UI_TRUSTED_PROXY_IPS]:-} == host && -z $BUNNY_UI_TRUSTED_PROXY_IPS ]]; then
        "${compose[@]}" create --no-build app || return 1
        find_proxy
    fi
    up_and_wait --no-deps app || return 1
    if [[ $finishing == true ]]; then
        journal[stage]=3
        write_values "$state/update" journal || return 1
    fi
    up_and_wait "$@"
}

# Stop everything, save the data, and note the backup. So nothing is received that the backup
# does not have. If a step fails, start what ran before, and return 1.
stop_and_save() { # COMMAND THAT NOTES IT
    local containers
    containers=$(running_services) || return 1
    if stop_all && make_backup "$HOME" "$schema" && "$1"; then return; fi
    # shellcheck disable=SC2086 # One ID on each line.
    if [[ -n $containers ]] && ! docker start $containers > /dev/null; then
        printf 'BunnyUI did not start again. To start it, run: %s up\n' "$self" >&2
    fi
    return 1
}

# Start the chosen version. Data never moves to a newer version without a backup.
start() {
    local facts saved='' reason
    start_database || fail 'The database did not start. The lines above say why.'
    read_data_state || fail 'The database does not answer. Nothing has changed.'
    if [[ -n $schema ]]; then
        facts=$(image_facts "$BUNNY_UI_INSTALL_IMAGE") ||
            fail 'The BunnyUI image does not work on this computer. Nothing has changed.'
        grep -Fxq -- "$schema" <<< "$facts" || reject_older_image
        if is_change_due "$facts"; then
            # The update has made a backup, and until stage 3, nothing was received since.
            if [[ $finishing == true && ${journal[stage]} == 1 && -s ${journal[backup]:-}/database.dump ]]; then
                saved=${journal[backup]}
                read_values "$saved/version" version
                # A job of the interrupted run can still work on the database.
                { stop_all && end_sessions; } || fail "BunnyUI could not be stopped. Try again with: $self up"
            else
                printf 'This version changes the database, so BunnyUI makes a backup first.\n'
                stop_and_save remember_backup ||
                    fail 'The backup failed, so BunnyUI did not change the database. Is the disk full?'
                saved=$backup_dir
            fi
        fi
    fi
    # Another version was asked for, so the one of an unfinished update no longer counts.
    [[ $finishing == true || ${journal[stage]:-0} == 0 ]] || drop_journal
    if ! run_job migrate; then
        [[ -n $saved ]] || fail 'BunnyUI could not prepare its database. The lines above say why.'
        reason='The change of the database failed, and BunnyUI is stopped.'
        if [[ -z ${version[app]:-} ]] || ! way_back; then
            fail "$reason Your data is saved in $saved. Try again with: $self up"
        fi
        fail "$reason To return to the version and the data from before, run: $back"
    fi
    if ! start_services "$@"; then
        reason='BunnyUI did not start. The lines above say why. If its port is already taken, set another one, such as BUNNY_UI_APP_PORT=4190, and start again.'
        if is_other_version && way_back; then
            reason+=" To return to the version from before, run: $back"
        fi
        if [[ $new == true && -d $state/finder ]]; then
            reason+=" To start without the search for radios, run: $self up --no-usb"
        fi
        fail "$reason"
    fi
}

# The commit of this checkout, or nothing if it has changes of its own.
clean_commit() {
    if git -C "$root" diff --quiet HEAD -- 2>/dev/null; then
        git -C "$root" rev-parse HEAD
    fi
}

# Record the version after a healthy start.
record_installed() {
    local app publisher='' commit=''
    app=$(image_name "$BUNNY_UI_INSTALL_IMAGE")
    if [[ -n ${BUNNY_UI_INSTALL_PUBLISHER_IMAGE:-} ]]; then
        publisher=$(image_name "$BUNNY_UI_INSTALL_PUBLISHER_IMAGE")
    fi
    if [[ $app == "${installed[app]:-}" && $build_checkout == false ]]; then
        commit=${installed[commit]:-}
    else
        commit=$(clean_commit)
    fi
    installed=([app]=$app)
    [[ -z $publisher ]] || installed[publisher]=$publisher
    [[ -z $commit ]] || installed[commit]=$commit
    write_values "$state/installed" installed
    keep_images
}

# Whether nobody has created the owner account yet.
needs_owner() {
    [[ $("${compose[@]}" exec -T database psql -U bunnyui -d bunnyui -Atc \
        'SELECT count(*) FROM auth_owner' 2>/dev/null) == 0 ]]
}

# Older installers did not record the version, but their containers still name it.
adopt_version() {
    [[ -z ${installed[app]:-} ]] || return 0
    note_running
    [[ -n ${running[app]:-} ]] || return 0
    copy_values running installed
    write_values "$state/installed" installed
}

# Keep what worked: the choices of the person, and the version.
remember() {
    if (( ${#settings[@]} )) || [[ -e $state/settings ]]; then
        write_values "$state/settings" settings
    fi
    forget_result
    forget_button
    record_installed
    drop_journal
}

# Say what is missing before anything is downloaded. A command with sudo is only printed.
check_docker() {
    local endpoint socket start='sudo systemctl start docker'
    # "command" is also a variable here, and this is the program of the shell.
    builtin command -v docker > /dev/null ||
        fail 'Docker is not installed. See https://docs.docker.com/engine/install/'
    docker compose version > /dev/null 2>&1 ||
        fail 'The Compose plugin of Docker is missing. Nothing has changed. See https://docs.docker.com/compose/install/linux/'
    endpoint=${DOCKER_HOST:-}
    if [[ -z $endpoint || -n ${DOCKER_CONTEXT:-} ]]; then
        endpoint=$(docker context inspect --format '{{.Endpoints.docker.Host}}')
    fi
    [[ $endpoint == unix://* ]] || fail 'Run the installer on the host of the local Docker Engine.'
    if docker version > /dev/null 2>&1; then return; fi
    socket=${endpoint#unix://}
    if [[ -S $socket && ! -w $socket ]]; then
        # shellcheck disable=SC2016 # The person runs this text.
        fail 'Your account may not use Docker. Nothing has changed. Run `sudo usermod -aG docker "$USER"`, then sign out and in again. This gives your account full control of this computer.'
    fi
    # An engine without root has its socket in a directory of the person.
    if [[ $socket == /run/user/* ]]; then start='systemctl --user start docker'; fi
    fail "Docker does not answer. Nothing has changed. To start it, run: $start"
}

# The app listens only on this computer. Its own port is taken while it runs.
check_port() {
    local port=${BUNNY_UI_APP_PORT:-4180}
    [[ -z $("${compose[@]}" ps --quiet app) ]] || return 0
    if (exec 3<> "/dev/tcp/127.0.0.1/$port") 2> /dev/null; then
        fail "Port $port is taken. Run: BUNNY_UI_APP_PORT=$((port + 10)) $self up"
    fi
}

# The part after # stays in the browser, and the page takes the token from it.
invite_owner() {
    local token link
    token=$(<"$BUNNY_UI_SECRET_DIR/setup_token")
    if [[ $BUNNY_UI_FIXTURE_MODE == true ]]; then
        printf 'BunnyUI is ready at %s\n' "$(address)"
        printf 'To create your owner account, use this setup token: %s\n' "$token"
        return
    fi
    link=$(address)
    printf 'BunnyUI is ready. Open this link to create your account:\n  %s/#setup=%s\n' "${link%/}" "$token"
    printf '%s\n' 'It works once. Keep it private until your account exists.'
}

# BunnyUI works already, so nothing here can stop it or return to another version. The app in
# its container asks for the link, and says the same as the page.
join_tailnet() {
    local link open_end status=0 again_command="$self up --tailscale${tailscale_name:+ $tailscale_name}"
    printf 'BunnyUI is ready at %s\n' "$(address)"
    # The approval can take a while, and other commands may run meanwhile.
    exec 9>&-
    # This input ends with the installer, and then the command in the container ends too.
    exec {open_end}<> <(:)
    link=$("${compose[@]}" exec -T app python -m bunnyui.runtime.cli web-name \
        ${tailscale_name:+--name "$tailscale_name"} <&"$open_end") || status=$?
    if (( status == 0 )) && [[ $link == https://*.ts.net ]]; then
        # Somebody can have created the account meanwhile.
        if needs_owner; then
            printf 'Open this link on a device in your Tailscale network to create your account:\n  %s/#setup=%s\n' \
                "$link" "$(<"$BUNNY_UI_SECRET_DIR/setup_token")"
        else
            printf 'In your Tailscale network, open BunnyUI at %s\n' "$link"
        fi
        return
    fi
    if needs_owner; then invite_owner; fi
    # Somebody changed or removed the name on the page, and the command said so.
    (( status != 3 )) || exit 1
    fail "BunnyUI runs, but it has no address in Tailscale yet. To go on, run: $again_command"
}

# What this computer has or lacks for radios matters once.
mention_radios() {
    [[ $new == true && -d $state/finder && ! -e $state/no-usb ]] || return 0
    serial_group > /dev/null ||
        printf '%s\n' 'This system has no dialout or uucp group, so BunnyUI may not open a radio on USB.'
    if [[ ! -d $state/bluetooth && -S /run/dbus/system_bus_socket && -n $(ls -A /sys/class/bluetooth 2>/dev/null) ]]; then
        printf 'Is your radio on Bluetooth? Run: %s up --bluetooth\n' "$self"
    fi
}

check_host() {
    (( BUNNY_UI_UID != 0 )) || fail 'Run this without sudo, from your own account.'
    [[ $BUNNY_UI_FIXTURE_MODE == false || $BUNNY_UI_FIXTURE_MODE == true ]] ||
        fail 'BUNNY_UI_FIXTURE_MODE must be true or false.'
    choose_platform
}

check_fixture_mode() {
    [[ -e $BUNNY_UI_SECRET_DIR ]] || return 0
    local mode="$BUNNY_UI_SECRET_DIR/fixture_mode"
    [[ -f $mode && $(<"$mode") == "$BUNNY_UI_FIXTURE_MODE" ]] ||
        fail 'Use the original fixture mode or choose a new installation directory.'
}

# A restore that stopped halfway left data that no version may use yet.
reject_pending_restore() {
    [[ -e $state/restore-pending ]] || return 0
    local again
    read_values "$state/restore-pending" pending
    if [[ -n ${pending[backup]:-} ]]; then
        printf 'To return to the data from before the restore, run: %s\n' \
            "$(restore_command "${pending[backup]}")" >&2
    fi
    printf -v again '%s restore %q' "$self" "${pending[source]:-BACKUP}"
    fail "A restore did not finish, and BunnyUI is stopped. To repeat it, run: $again"
}

# Read the state of an update that has not ended.
load_journal() {
    [[ -e $state/update ]] || return 0
    grep -Fxq "format=$update_format" "$state/update" ||
        fail "An installer of another version began an update, and left $state/update. Nothing has changed."
    read_values "$state/update" journal
}

drop_journal() {
    rm -f -- "$state/update"
    sync -- "$state"
    # This full copy also holds text that waits to be sent.
    rm -f -- "$state/update.dump" "$state/update.dump.partial"
}

mention_journal() {
    [[ -e $state/update ]] || return 0
    # A running update holds the lock.
    if flock --nonblock "$state/install.lock" true; then
        printf 'An update was interrupted. To finish it, run: %s up\n' "$self" >&2
    fi
}

has_database() {
    docker volume inspect "${BUNNY_UI_PROJECT}_database" > /dev/null 2>&1
}

repo() {
    GIT_TERMINAL_PROMPT=0 git -C "$root" "$@" < /dev/null
}

# Whether the files of the update are those of the present commit. Git can be cut off in the
# middle of a move. The update has checked that none of these files had changes of their own.
are_files_whole() {
    [[ -n ${journal[from]:-} ]] || return 0
    [[ ! -e $(repo rev-parse --absolute-git-dir)/index.lock ]] || return 1
    repo diff --name-only -z "${journal[from]}" "${journal[commit]}" |
        (cd -- "$root" && xargs -0 -r git --literal-pathspecs diff --quiet HEAD --)
}

reject_mixed_files() {
    if ! are_files_whole; then fail_mixed_files; fi
}

fail_mixed_files() {
    local repair
    printf -v repair 'rm -f %q && git -C %q stash --include-untracked' \
        "$(repo rev-parse --absolute-git-dir)/index.lock" "$root"
    fail "An update was interrupted while it replaced the files of BunnyUI, and nothing was started. To repair them, run: $repair   Then repeat this command."
}

# Either all files change, or none.
move_files() { # COMMIT
    repo merge --quiet --ff-only "$1" && { sync --file-system -- "$root" || true; }
}

# Continue the update that was interrupted, with its own files.
finish_files() {
    reject_mixed_files
    [[ -n ${journal[from]:-} ]] || return 0
    repo merge-base --is-ancestor "${journal[commit]}" HEAD && return
    move_files "${journal[commit]}" || fail_mixed_files
    exec "${again[@]}" up "${arguments[@]}"
}

check_checkout() {
    command -v git > /dev/null || fail 'The update needs Git.'
    [[ $(repo rev-parse --show-toplevel 2>/dev/null) == "$root" ]] ||
        fail 'The update needs a folder that was made with git clone. Nothing has changed.'
    [[ $(repo symbolic-ref --quiet HEAD) == refs/heads/main ]] ||
        fail 'This folder does not follow new versions, so nothing has changed. To follow them, run: git remote set-branches --add origin main && git fetch origin && git switch main'
    # Two installations can share these files.
    exec 8>"$(repo rev-parse --absolute-git-dir)/bunny-ui.lock"
    flock --nonblock 8 || fail 'Another installation updates these files now. Try again when it has finished.'
}

# Get the files of a commit, and check that Git can move to them. This sets from to the present
# commit, or to nothing if the files are already as new.
check_files() { # COMMIT
    from=
    repo fetch --quiet origin "$1" || fail 'Git could not get the new files. The lines above say why. Nothing has changed.'
    if ! repo merge-base --is-ancestor HEAD "$1"; then
        # A clone without history does not know that it is ahead.
        if ! repo merge-base --is-ancestor "$1" HEAD &&
            [[ $(repo rev-parse --is-shallow-repository) == true ]]; then
            repo fetch --quiet --unshallow origin ||
                fail 'Git could not get the history of the files. The lines above say why. Nothing has changed.'
        fi
        if repo merge-base --is-ancestor "$1" HEAD; then return; fi
        repo merge-base --is-ancestor HEAD "$1" ||
            fail 'This folder has commits of its own, so its files cannot be updated. Nothing has changed.'
    fi
    [[ $(repo rev-parse HEAD) != "$1" ]] || return 0
    repo update-index -q --refresh > /dev/null || true
    repo read-tree --dry-run -u -m HEAD "$1" ||
        fail 'A file that you changed or added is in the way of the new files. The lines above name it. Nothing has changed.'
    from=$(repo rev-parse HEAD)
}

# Run the new installer once from a directory of its own, before anything changes. It has to
# accept the present settings. Get all images that it names, because the network can fail later.
check_new_installer() { # COMMIT
    local files=$state/update.files image images
    rm -rf -- "$files"
    mkdir -- "$files"
    images=$(repo archive "$1" deploy | tar --extract --directory "$files" &&
        BUNNY_UI_REPORT='' BUNNY_UI_IMAGE=$new_app BUNNY_UI_PUBLISHER_IMAGE=$new_publisher \
            "${again[@]:0:${#again[@]} - 1}" "$files/deploy/compose.sh" config --images) ||
        fail 'The files of the new version do not work here. The lines above say why. Nothing has changed.'
    rm -rf -- "$files"
    mapfile -t images <<< "$(sort -u <<< "$images")"
    for image in "${images[@]}"; do
        docker image inspect "$image" > /dev/null 2>&1 || pull "$image"
    done
}

free_space() { # Reads the output of df and prints KiB.
    local free
    read -r
    read -r _ _ _ free _
    printf '%s' "$free"
}

check_space() {
    local size free place
    size=$(query "SELECT pg_database_size('bunnyui') / 1024") || fail 'The database does not answer. Nothing has changed.'
    free=$("${compose[@]}" exec -T database df -Pk /var/lib/postgresql | free_space)
    (( free >= 3 * size + 2 * 1024 * 1024 )) ||
        fail "The disk of Docker needs $(( 3 * size / 1024 + 2048 )) MiB of free space for a safe update, and has $(( free / 1024 )) MiB. Nothing has changed."
    for place in "$HOME" "$state"; do
        free=$(df -Pk -- "$place" | free_space)
        (( free >= 2 * size + 512 * 1024 )) ||
            fail "The disk of $place needs $(( 2 * size / 1024 + 512 )) MiB of free space for the backup, and has $(( free / 1024 )) MiB. Nothing has changed."
    done
}

# Whether a release is newer. A test version such as v1.2.0-rc1 comes before v1.2.0.
is_newer() { # NEW OLD
    local base=${2%%-*}
    [[ $1 != "$2" ]] && { [[ $1 == "$base" ]] ||
        [[ $(printf '%s\n' "$1" "$base" | sort --version-sort | tail -n 1) == "$1" ]]; }
}

# Run the update in its own session, and show what it writes. So a closed window does not
# stop it in the middle.
show_update() {
    local log=$state/update.log run status=0
    : > "$log"
    trap 'printf "\nThe update goes on without this window. Its messages are in %s\n" "$state/update.log"; exit 130' INT HUP
    BUNNY_UI_UPDATE_RUN=1 setsid "${again[@]}" update > "$log" 2>&1 < /dev/null &
    run=$!
    tail -n +1 --follow --pid="$run" -- "$log" 9>&- || true
    wait "$run" || status=$?
    exit "$status"
}

# The last words of an update that stopped for a reason that nobody foresaw.
explain_end() {
    local status=$?
    if (( status )) && [[ $explained == false ]]; then
        fail "The update stopped. To continue, run: $self up"
    fi
}

# Nothing but the services has changed yet, so start them again.
go_on_as_before() { # REASON
    # shellcheck disable=SC2086 # One ID on each line.
    if [[ -z $containers ]] || docker start $containers > /dev/null; then
        drop_journal
        fail "$1 Nothing has changed, and BunnyUI runs as before."
    fi
    fail "$1 The data has not changed, but BunnyUI did not start again. To start it, run: $self up"
}

# Return to the version, the files, and the data from before the update. Only the process that
# made the full copy runs this, once, and only before anything was received or sent.
return_to_old() {
    local failed='The update did not work, and the return to the version from before did not work either. BunnyUI is stopped, and your data is safe.'
    printf '\nThe new version does not work here. BunnyUI returns to the version from before.\n' || true
    if [[ -n ${journal[backup]:-} ]]; then back=$(restore_command "${journal[backup]}"); else back=$(start_command); fi
    failed+=" Run: $back"
    if ! stop_all; then
        report back "$back"
        fail "$failed"
    fi
    if [[ -n $from && $(repo rev-parse HEAD) != "$from" ]]; then
        repo reset --quiet --keep "$from" ||
            printf 'The files stay new. The version from before works with them too.\n' || true
    fi
    if ! are_files_whole || ! start_database || ! end_sessions ||
        { [[ -n ${journal[backup]:-} ]] && ! replace_data "$state/update.dump"; } || ! run_job migrate; then
        report back "$back"
        fail "$failed"
    fi
    # From here on, this is the installation from before.
    rm -f -- "$state/update"
    sync -- "$state"
    start_services --remove-orphans ||
        fail "The update did not work. The version and the data from before are back, but BunnyUI did not start. The lines above say why. Try again with: $self up"
    drop_journal
    report returned true
    fail 'The update did not work. BunnyUI runs the version from before, with all its data.'
}

update() {
    local target commit name version_name old_name facts containers from='' new_app new_publisher=''
    local -A found=()
    reject_pending_restore
    load_journal
    if [[ -e $state/update ]]; then
        unset BUNNY_UI_IMAGE BUNNY_UI_PUBLISHER_IMAGE
        explained=true
        [[ ${journal[stage]} == 0 ]] || exec "${again[@]}" up
        # The services were stopped, and nothing else. Start them, and then update.
        "${again[@]}" up || exit 1
        explained=false
        journal=()
    fi

    # Check everything first. Nothing changes in this part.
    check_checkout
    adopt_settings
    has_database || fail 'The database of this installation is missing. Does Docker use another context? Nothing has changed.'
    adopt_version
    [[ -n ${installed[app]:-} ]] ||
        fail "BunnyUI does not know which version made its data. Nothing has changed. First run: $self up"
    target=${BUNNY_UI_IMAGE:-}
    if [[ -z $target ]]; then
        [[ ${installed[app]} != sha256:* ]] ||
            fail "This version was built on this computer, so nothing has changed. To get newer files and build them, run: git -C $root pull && $self up --build"
        target=${installed[app]%@*}:latest
    fi
    name=${BUNNY_UI_PUBLISHER_IMAGE:-}
    unset BUNNY_UI_IMAGE BUNNY_UI_PUBLISHER_IMAGE
    get_image "${installed[app]}"
    configure
    copy_values installed previous
    if [[ -n ${BUNNY_UI_INSTALL_PUBLISHER_IMAGE:-} ]]; then get_image "$BUNNY_UI_INSTALL_PUBLISHER_IMAGE"; fi
    if ! read_data_state 2>/dev/null; then
        start_database || fail 'The database did not start. The lines above say why.'
        read_data_state || fail 'The database does not answer. Nothing has changed.'
    fi
    [[ -n $schema ]] || fail "The database is empty. Nothing has changed. First run: $self up"
    check_space

    keep_images
    pull "$target"
    new_app=$(image_name "$target")
    commit=$(image_label "$target" revision)
    version_name=$(image_label "$target" version)
    if [[ ! $commit =~ ^[0-9a-f]{40}$ || ! $version_name =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
        fail "$target does not say which release it is. Nothing has changed."
    fi
    if [[ -n ${BUNNY_UI_INSTALL_PUBLISHER_IMAGE:-} ]]; then
        [[ -n $name ]] || name=$(publisher_name "$target") ||
            fail 'Set BUNNY_UI_PUBLISHER_IMAGE to the matching publisher image when using an app digest.'
        pull "$name"
        new_publisher=$(image_name "$name")
        [[ $(image_label "$name" revision) == "$commit" && $(image_label "$name" version) == "$version_name" ]] ||
            fail 'The two images of the new version do not belong together. Nothing has changed. Try again later.'
    fi
    if [[ ${installed[app]} != sha256:* ]]; then
        old_name=$(image_label "${installed[app]}" version)
        [[ $old_name =~ ^v[0-9]+\.[0-9]+\.[0-9]+(-.*)?$ ]] ||
            fail 'The installed version does not say which release it is. Nothing has changed.'
        if ! is_newer "$version_name" "$old_name"; then
            if [[ $version_name == "$old_name" ]]; then
                printf 'BunnyUI already has the newest version, %s.\n' "$old_name"
            else
                printf 'BunnyUI stays on version %s, because %s is older.\n' "$old_name" "$version_name"
            fi
            forget_result
            exit 0
        fi
    fi
    facts=$(image_facts "$new_app") || fail 'The new version does not work on this computer. Nothing has changed.'
    grep -Fxq -- "$schema" <<< "$facts" || fail 'The new version cannot read the data of this installation. Nothing has changed.'
    check_files "$commit"
    if [[ -n $from ]]; then check_new_installer "$commit"; else check_new_installer HEAD; fi

    # Stop, and save the data if the new version changes it.
    journal=([format]=$update_format [stage]=0)
    containers=$(running_services) ||
        fail 'Docker does not answer. Nothing has changed.'
    write_values "$state/update" journal || fail "Cannot write to $state. Nothing has changed."
    stop_all || go_on_as_before 'BunnyUI could not be stopped.'
    if is_change_due "$facts"; then
        if ! { make_backup "$HOME" "$schema" && remember_backup &&
            dump_database "$state/update.dump" "$schema"; }; then
            go_on_as_before 'The backup failed.'
        fi
        journal[backup]=$backup_dir
    fi
    journal[stage]=1
    journal[app]=$new_app
    [[ -z $new_publisher ]] || journal[publisher]=$new_publisher
    if [[ -n $from ]]; then
        journal[from]=$from
        journal[commit]=$commit
    fi
    write_values "$state/update" journal || go_on_as_before "Cannot write to $state."

    # From here on, the new installer does the work, and this one watches.
    if [[ -n $from ]] && ! move_files "$commit"; then return_to_old; fi
    if ! env -u BUNNY_UI_REPORT "${again[@]}" up; then
        if [[ -e $state/update ]]; then
            if grep -Fxq stage=1 "$state/update"; then return_to_old; fi
            if way_back; then
                fail "The new version has started, but a part of it does not work. To return to the version from before, run: $back"
            fi
        fi
        fail "The new version has started, but a part of it does not work. Try again with: $self up"
    fi
    read_values "$state/installed" found
    note_running
    [[ ${found[app]:-} == "$new_app" && ${running[app]:-} == "$new_app" ]] ||
        fail "The update ended, but another version runs. To start the new one, run: $self up"
    way_back || true
    printf 'BunnyUI now has version %s.\n' "$version_name"
}

# Choose the version that a backup directory names.
use_backup_version() { # DIRECTORY
    local data commit
    printf -v data 'To return only the data, run: %s restore %q' "$self" "$1/database.dump"
    read_values "$1/version" version
    [[ -n ${version[app]:-} ]] || fail "This backup does not say which version made it. $data"
    unset BUNNY_UI_IMAGE BUNNY_UI_PUBLISHER_IMAGE
    if [[ ${version[app]} == sha256:* ]] &&
        ! docker image inspect "${version[app]}" "${version[publisher]:-${version[app]}}" > /dev/null 2>&1; then
        commit=${version[commit]:-}
        [[ -n $commit ]] || fail "This backup is from a local build that is gone. $data"
        [[ $commit == "$(clean_commit)" ]] ||
            fail "This backup is from a local build of commit $commit, which is gone. Check out that commit and run this command again. $data"
        build_checkout=true
        return
    fi
    get_image "${version[app]}"
    copy_values version installed
}

archive_schema() { # FILE
    "${compose[@]}" exec -T database pg_restore --schema=public --data-only \
        --table=alembic_version --file=- < "$1" | sed -n '/^COPY public.alembic_version /{n;p}'
}

# Replace the whole application schema in one transaction. Only a complete archive is
# followed by COMMIT, and only a committed one by the random answer.
replace_data() { # FILE
    local answer output
    answer=$(od -An -N32 -tx1 /dev/urandom | tr -d ' \n')
    output=$({
        printf 'BEGIN;\nDROP SCHEMA IF EXISTS public CASCADE; CREATE SCHEMA public;\n'
        "${compose[@]}" exec -T database pg_restore -U bunnyui --schema=public \
            --no-owner --no-acl --file=- < "$1" &&
            printf "\nCOMMIT;\nSELECT '%s';\n" "$answer"
    } 2>> "$state/restore.log" | "${compose[@]}" exec -T database psql -U bunnyui -d bunnyui \
        --no-psqlrc --quiet --tuples-only --no-align --set=ON_ERROR_STOP=1 --file=- \
        2>> "$state/restore.log") && grep -Fxq -- "$answer" <<< "$output"
}

# From here on, only a restore can start BunnyUI.
note_restore() {
    pending[source]=$source
    [[ -z ${backup_dir:-} ]] || pending[backup]=$backup_dir
    write_values "$state/restore-pending" pending
}

restore() { # BACKUP
    local source dump facts wanted backup_dir=''
    source=$(realpath -e -- "$1" 2>/dev/null) || fail "There is no backup at $1."
    dump=$source
    if [[ -d $source ]]; then dump=$source/database.dump; fi
    [[ -f $dump && -r $dump ]] || fail "There is no backup at $1."
    [[ $source != *[[:cntrl:]]* ]] || fail 'The path of the backup contains a control character.'
    [[ -e $BUNNY_UI_SECRET_DIR ]] ||
        fail "Copy the secrets directory of the old computer to $BUNNY_UI_SECRET_DIR first. Without it, saved passwords and channel keys cannot be opened. If you do not have it, run $self up once, and restore again."
    read_values "$state/restore-pending" pending
    load_journal
    reject_mixed_files
    adopt_settings
    adopt_version
    copy_values installed previous
    if [[ -d $source ]]; then use_backup_version "$source"; fi
    printf 'Restore only a file that you made. It can change everything in BunnyUI.\n'
    configure
    note_running
    get_images
    mkdir -p -- "$BUNNY_UI_RUNTIME_DIR"
    start_database || fail 'The database did not start. The lines above say why.'
    if ! "${compose[@]}" exec -T database pg_restore --file=/dev/null < "$dump" > /dev/null 2>&1 ||
        ! wanted=$(archive_schema "$dump" 2>/dev/null) || [[ ! $wanted =~ ^[0-9A-Za-z_]+$ ]]; then
        fail 'This file cannot be read as a backup of BunnyUI. Nothing has changed.'
    fi
    facts=$(image_facts "$BUNNY_UI_INSTALL_IMAGE") ||
        fail 'The BunnyUI image does not work on this computer. Nothing has changed.'
    grep -Fxq -- "$wanted" <<< "$facts" ||
        fail "This backup is from a newer version of BunnyUI. Nothing has changed. First run: $self update"
    # The data of an unfinished restore is not worth keeping. The first backup is.
    schema=
    if [[ -z ${pending[source]:-} && $save_first == true ]]; then
        read_data_state || fail 'The database does not answer. Nothing has changed.'
    fi
    if [[ -n $schema ]]; then
        printf 'BunnyUI stops, and saves the present data first.\n'
        stop_and_save note_restore ||
            fail 'The backup of the present data failed, so the data has not changed. Is the disk full? If the database is damaged, add --no-backup after restore.'
    else
        note_restore || fail "Cannot write to $state. Nothing has changed."
    fi
    rm -f -- "$state/restore.log"
    if ! { stop_all && end_sessions && replace_data "$dump" && run_job migrate && run_job restored; }; then
        [[ ! -s $state/restore.log ]] || printf 'Details are in %s\n' "$state/restore.log" >&2
        reject_pending_restore
    fi
    # The data belongs to this version now, also when the start below fails.
    record_installed
    drop_journal
    rm -f -- "$state/restore-pending" "$state/restore.log"
    sync -- "$state"
    start_services ||
        fail "The data is restored, but BunnyUI did not start. The lines above say why. Try again with: $self up"
    remember
    printf 'Restored %s\n' "$source"
    printf 'Sign in again. Old API keys no longer work, and sending is paused until you turn it on.\n'
}

address() {
    printf '%s' "${BUNNY_UI_PUBLIC_ORIGIN:-http://127.0.0.1:${BUNNY_UI_APP_PORT:-4180}}"
}

# Every command that contacts an engine must use this installation's local host.
case "$command" in
    up | update | down | backup | restore | ps | logs | exec)
        check_docker
        ;;
esac

case "$command" in
    down | backup | setup-token | ps | logs | config | exec) mention_journal ;;
esac

case "$command" in
    up)
        check_host
        lock_installation
        check_fixture_mode
        reject_pending_restore
        adopt_settings
        load_journal
        if [[ -n ${installed[app]:-} ]] && ! has_database; then
            fail "The database of this installation is missing, and a start would make an empty one. Does Docker use another context? To begin again without the old data, remove $state/installed"
        fi
        if [[ $bluetooth == true && ! -S /run/dbus/system_bus_socket ]]; then
            fail 'This computer has no Bluetooth service. Install and start BlueZ, and then try again.'
        fi
        if [[ ! -e $BUNNY_UI_SECRET_DIR && $BUNNY_UI_FIXTURE_MODE == false ]]; then new=true; fi
        remember_radios
        if [[ ${journal[stage]:-0} != 0 && -z ${BUNNY_UI_IMAGE:-} && $build_checkout == false ]]; then
            finish_files
            finishing=true
            export BUNNY_UI_IMAGE=${journal[app]}
            if [[ -n ${journal[publisher]:-} ]]; then export BUNNY_UI_PUBLISHER_IMAGE=${journal[publisher]}; fi
        fi
        choose_button "$update_button"
        configure
        note_running
        if [[ -n ${installed[app]:-} ]]; then
            copy_values installed previous
        else
            copy_values running previous
        fi
        # An unfinished update may have stopped the app in the middle of a start.
        [[ $finishing == true ]] || check_port
        get_images
        make_secrets
        start "$@"
        remember
        if is_other_version && way_back; then
            printf 'To return to the version from before, run: %s\n' "$back"
        elif [[ -n ${previous[app]:-} && -z ${BUNNY_UI_IMAGE:-} && $build_checkout == false ]]; then
            printf 'The version has not changed. To get the newest one, run: %s update\n' "$self"
        fi
        if [[ $tailscale == true ]]; then
            mention_radios
            join_tailnet
            exit
        fi
        if needs_owner; then invite_owner; else printf 'BunnyUI is ready at %s\n' "$(address)"; fi
        mention_radios
        ;;
    update)
        (( $# == 0 )) || fail 'update has no options. Use up with them before or after it.'
        [[ -e $BUNNY_UI_SECRET_DIR ]] || fail "BunnyUI is not installed here. To install it, run: $self up"
        lock_installation --nonblock ||
            fail 'Another BunnyUI command is still running. Try again when it has finished.'
        [[ -n ${BUNNY_UI_UPDATE_RUN:-} ]] || show_update
        trap explain_end EXIT
        check_host
        check_fixture_mode
        update
        ;;
    backup)
        [[ -e $BUNNY_UI_SECRET_DIR ]] || fail 'BunnyUI is not installed here.'
        lock_installation
        # The image of the version can be gone, and a download needs the platform.
        choose_platform
        reject_pending_restore
        configure
        note_running
        if ! read_data_state || ! make_backup "${1:-$HOME}" "$schema"; then
            fail 'The backup failed. Is BunnyUI running?'
        fi
        ;;
    restore)
        (( $# == 1 )) || fail "Name one backup, such as: $self restore ~/bunny-ui-backup.Ab12Cd34"
        check_host
        lock_installation
        check_fixture_mode
        restore "$1"
        printf 'BunnyUI is ready at %s\n' "$(address)"
        ;;
    setup-token)
        cat -- "$BUNNY_UI_SECRET_DIR/setup_token"
        ;;
    down)
        [[ -d $state ]] || exit 0
        lock_installation
        configure
        "${compose[@]}" down "$@"
        remove_button
        rm -rf -- "$button_dir"
        ;;
    # Only the units of the button run this. Installed units keep the name for good.
    update-helper)
        case "${1:-}" in
            '') answer_button ;;
            ended) after_button ;;
            finish) finish_after_boot ;;
        esac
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
