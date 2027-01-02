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
                        --phones ADDRESS
                                     Let the Meshtastic app on phones in your home network
                                     connect, at this address of this computer. Remembered.
                                     "--phones off" ends it.
                        --tailscale [NAME]
                                     Give BunnyUI an address in your Tailscale network, by
                                     default with the name bunnyui. Prints a link to approve it.
                        --build      Build this checkout instead.
                        --update-button [off]
                                     Let an administrator start "update" from the web page.
                                     Remembered.
  update              Get the newest release and start it. If the new version does not start,
                      BunnyUI returns to the version and the data from before. If only a part
                      of it fails later, this prints the command that returns.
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

# Read the output of df: the name and the size of the file system, and its free KiB.
read_space() {
    local line
    { read -r && read -r line; } || return 1
    [[ $line =~ ^(.*[^ ])\ +([0-9]+)\ +[0-9]+\ +(-?[0-9]+)\ +[0-9-]+%?\  ]] || return 1
    disk="${BASH_REMATCH[1]} ${BASH_REMATCH[2]}"
    free=${BASH_REMATCH[3]}
}

# Whether the disk of one of these directories is full, and the words for that.
full_disk() { # DIRECTORY...
    local place disk free
    for place; do
        read_space < <(df -Pk -- "$place" 2>/dev/null) || continue
        (( free < 512 * 1024 )) || continue
        printf 'The disk is full: %s has %s MiB of free space, and BunnyUI needs at least 512 MiB. Make room first. ' \
            "$place" "$(( free / 1024 ))"
        return 0
    done
    return 1
}

# With a full disk, all other words only name what came of it. So say it first.
name_full_disk() {
    local places=("${root:-$HOME}" "${state:-$HOME}" "$HOME") engine
    if [[ -n ${compose[*]:-} ]] && engine=$(timeout 10 docker info --format '{{.DockerRootDir}}' 2>/dev/null); then
        places+=("$engine")
    fi
    full_disk "${places[@]}" || true
}

explained=false
fail() {
    local reason=$1
    [[ $reason == 'The disk '* ]] || reason=$(name_full_disk)$reason
    printf '%s\n' "$reason" >&2 || true
    report reason "$reason"
    explained=true
    exit 1
}

# The address of this computer on the network that leads to the internet. Nothing is sent.
home_address() {
    ip -4 -o route get 192.0.2.1 2>/dev/null | sed -n 's/^.* src \([0-9.]*\).*$/\1/p'
}

suggest_phones() {
    local address
    address=$(home_address) || address=
    fail "Choose the address of this computer on your home network, for example: up --phones ${address:-192.168.1.20}"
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
phones=
# Whether this start leaves out the port for phones.
phones_wait=false
save_first=true
# Whether this start finishes an update.
finishing=false
# Whether this start ends the return from an update that did not work.
after_return=false
# Whether a restore goes on without the damaged notes of an update.
journal_damaged=false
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
        up:--phones)
            phones=${2:-}
            [[ -n $phones && $phones != -* ]] || suggest_phones
            shift
            ;;
        restore:--no-backup) save_first=false ;;
        *) break ;;
    esac
    shift
done
if [[ $command == up ]]; then
    for argument in "$@"; do
        case "$argument" in
            --build | --usb | --bluetooth | --no-usb | --phones | --tailscale | --update-button) fail "Put $argument directly after $command." ;;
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
    BUNNY_UI_OBSERVATION_FINGERPRINT_KEY_ID BUNNY_UI_VIRTUAL_NODE_PORT)
# The others hold the version of the containers, of a backup, and from before this start.
declare -A settings=() installed=() running=() version=() previous=() pending=() journal=()

# An update writes its state to $state/update, holds the lock as file 9, and then runs "up" of the
# new files without options and with BUNNY_UI_UPDATE_RUN=1, which says that it returns by itself if
# that fails before stage 3. That is a contract between an old installer and a newer one:
#   format=1    This number. A newer installer that does not know it changes nothing.
#   stage=0     Services may be stopped, and nothing else has changed.
#   stage=1     Start the version in app and publisher. The files move from commit "from" to
#               "commit", if these are given. The backup was made before any change.
#   stage=2     The new version did not work, and the return to the version from before began. That
#               is the one in installed, or in update.first. Nothing tries the new one again. Each
#               step can be repeated until the data and the files are back, and then this file goes.
#   stage=3     The new installer writes this before it starts anything besides the app. Until
#               then, nothing was received or sent, and the old installer can return.
# The new installer removes the file when everything is healthy. At stage 3, the version is in use but
# not complete, and a newer release can repair it. That update keeps this file as update.first, and
# puts it back if it ends before its own stage 1, or returns. So at stage 0, update.first counts.
update_format=1

# The form that a value must have. An unknown name has none.
value_pattern() {
    local octet='(25[0-5]|2[0-4][0-9]|1[0-9][0-9]|[1-9]?[0-9])'
    case "$1" in
        BUNNY_UI_APP_PORT | BUNNY_UI_VIRTUAL_NODE_PORT)
            printf '^([1-9][0-9]{0,3}|[1-5][0-9]{4}|6[0-4][0-9]{3}|65[0-4][0-9]{2}|655[0-2][0-9]|6553[0-5])$' ;;
        BUNNY_UI_PUBLIC_ORIGIN) printf '^https?://[][A-Za-z0-9.:-]+/?$' ;;
        BUNNY_UI_TRUSTED_PROXY_IPS) printf '^(host|[0-9A-Fa-f.:/, ]+)$' ;;
        BUNNY_UI_OBSERVATION_FINGERPRINT_KEY_ID) printf '^[a-z0-9]([a-z0-9._-]{0,62}[a-z0-9])?$' ;;
        # An address that only a home network has.
        phones) printf '^(10\.%s|192\.168|172\.(1[6-9]|2[0-9]|3[01]))\.%s\.%s$' "$octet" "$octet" "$octet" ;;
        commit | from) printf '^[0-9a-f]{40,64}$' ;;
        format) printf '^[0-9]{1,4}$' ;;
        update_button) printf '^on$' ;;
        stage) printf '^[0-3]$' ;;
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

# The ID and the name of each container. One that Docker lost has no name.
list_containers() { # [SERVICE]
    docker ps --all --no-trunc --filter "label=com.docker.compose.project=$BUNNY_UI_PROJECT" \
        --filter "label=com.docker.compose.service${1:+=$1}" --filter 'label=com.docker.compose.oneoff=False' \
        --format '{{.ID}} {{.Names}}'
}

service_container() { # SERVICE
    list_containers "$1" | sed -n 's/ ..*$//p' | sed -n 1p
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
        case "$name=$value" in
            *= | BUNNY_UI_APP_PORT=4180 | BUNNY_UI_PUBLIC_ORIGIN="http://127.0.0.1:$port" | \
                BUNNY_UI_OBSERVATION_FINGERPRINT_KEY_ID=observation-v1) continue ;;
        esac
        pattern=$(value_pattern "$name")
        if [[ ! -v $name && $value =~ $pattern ]]; then
            settings[$name]=$value
            export "$name=$value"
        fi
    done
    protect_origin
}

if [[ -n $phones && $phones != off && ! $phones =~ $(value_pattern phones) ]]; then
    fail "$phones is not an address of a home network, such as 192.168.1.20. Nothing has changed."
fi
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

# The name of an image without its tag and its digest. A registry can have a port.
repository() { # IMAGE
    local repo=${1%@*}
    if [[ ${repo##*/} == *:* ]]; then repo=${repo%:*}; fi
    printf '%s' "$repo"
}

# The publisher image has the name of the app image, with an addition.
publisher_name() { # APP_IMAGE
    local tag=latest
    if [[ $1 == *@* ]]; then
        tag=$(image_label "$1" version)
        [[ -n $tag ]] || return 1
    elif [[ $1 == sha256:* ]]; then
        return 1
    elif [[ ${1##*/} == *:* ]]; then
        tag=${1##*:}
    fi
    printf '%s-publisher:%s' "$(repository "$1")" "$tag"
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
        return 0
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

# Only the option opens a port to other devices, so an address from the shell does not count.
choose_phones() {
    unset BUNNY_UI_VIRTUAL_NODE_HOST_ADDRESS
    [[ -n ${settings[phones]:-} && $phones_wait == false ]] || return 0
    export BUNNY_UI_VIRTUAL_NODE_HOST_ADDRESS=${settings[phones]}
    compose+=(--file "$deploy_dir/compose.virtual-node.yaml" --file "$deploy_dir/compose.install-phones.yaml")
}

# Whether this computer has an address, as far as it can tell.
has_address() { # ADDRESS
    local addresses
    addresses=$(ip -4 -o addr show 2>/dev/null) || return 0
    grep -q " inet ${1//./\\.}[ /]" <<< "$addresses"
}

# Docker cannot start with an address that this computer does not have. Refuse a new one. A router
# can change one that worked, and then only the phones wait, and everything else starts.
check_phones() {
    phones_wait=false
    [[ -n ${settings[phones]:-} ]] && ! has_address "${settings[phones]}" || return 0
    [[ -z $phones ]] || fail "This computer does not have the address $phones. Nothing has changed."
    phones_wait=true
    # The start at the end of an update says it.
    [[ $command == update ]] ||
        printf 'Warning: this computer does not have the address %s now, so phones cannot connect. To choose another one, run: %s up --phones ADDRESS   To end this, run: %s up --phones off\n' \
            "${settings[phones]}" "$self" "$self" >&2
}

# Releases up to v0.1.6 have no program for the phones container, so ask the image. Then only the
# phones wait, and everything else starts.
check_phone_image() {
    [[ -n ${BUNNY_UI_VIRTUAL_NODE_HOST_ADDRESS:-} ]] || return 0
    local status=0 reason='this version of BunnyUI is too old for phones on your home network, so they wait until the next update'
    docker run --rm --network none --read-only --cap-drop ALL --security-opt no-new-privileges \
        --entrypoint python "$BUNNY_UI_INSTALL_IMAGE" -c 'import bunnyui.runtime.phone_port' > /dev/null 2>&1 || status=$?
    (( status != 0 )) || return 0
    # Python ends with 1 if the program is not there. Anything else says nothing about the version.
    if (( status == 1 )); then
        [[ -z $phones ]] || fail "This version of BunnyUI is too old for --phones, so phones stay off. First run: $self update"
    else
        [[ -z $phones ]] || fail 'The BunnyUI image does not work on this computer, so phones stay off.'
        reason='BunnyUI could not check whether this version is ready for phones on your home network, so they cannot connect now'
    fi
    phones_wait=true
    configure
    [[ $command == update ]] ||
        printf 'Warning: %s.\n' "$reason" >&2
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
    choose_phones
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
        return $?
    fi
    exec 9>"$state/install.lock"
    flock "$@" 9 || return 1
    exec "${again[@]}" "$command" "${arguments[@]}"
}

# Docker decides which images run here. The kernel can be 64-bit while the system and Docker are not.
choose_platform() {
    [[ $architecture == amd64 || $architecture == arm64 ]] ||
        fail 'BunnyUI needs a 64-bit system on an x86-64 or ARM computer. On a Raspberry Pi 4 or 5, install the 64-bit version of Raspberry Pi OS.'
    export DOCKER_DEFAULT_PLATFORM="linux/$architecture"
}

# Some versions of Docker accept an image for another processor, so look at what arrived.
pull() {
    local build='To build BunnyUI on this computer instead, run: ./deploy/compose.sh up --build'
    if ! docker pull "$1"; then
        # The image of an update that has started before can be gone for good.
        if [[ $finishing == true && ${journal[stage]} == 3 ]] && is_backup "${journal[backup]:-}"; then
            fail "Docker could not get $1. The lines above say why. Try again with: $self up   To return to the version and the data from before the update, run: $(restore_command "${journal[backup]}")"
        fi
        [[ $architecture == arm64 ]] || fail "Docker could not get $1. The lines above say why."
        fail "Docker could not get $1. If the lines above say that it has no ARM version, use a release after v0.1.6. $build"
    fi
    [[ $(docker image inspect --format '{{.Architecture}}' "$1") == "$architecture" ]] ||
        fail "$1 does not run on the processor of this computer. Releases up to v0.1.6 are only for x86-64. $build"
}

# A digest and a local build never change, so what is here already is right.
get_image() {
    if [[ $1 == *sha256:* ]] && docker image inspect "$1" > /dev/null 2>&1; then return 0; fi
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
    local facts
    keep_images
    if [[ $build_checkout == true ]]; then
        docker build --file "$deploy_dir/Dockerfile" \
            --tag "$BUNNY_UI_INSTALL_IMAGE" "$root"
    else
        get_image "$BUNNY_UI_INSTALL_IMAGE"
    fi
    [[ -n ${BUNNY_UI_INSTALL_PUBLISHER_IMAGE:-} ]] || return 0
    # Check this before the publisher gets its directory, which turns it on for good.
    if [[ $tailscale == true ]]; then
        facts=$(image_facts "$BUNNY_UI_INSTALL_IMAGE") ||
            fail 'The BunnyUI image does not work on this computer, so it gets no address in Tailscale.'
        grep -Fxq -- "$tailscale_schema" <<< "$facts" ||
            fail "The installed version cannot do this yet, so it gets no address in Tailscale. First run: $self update"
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
    local repo names name
    repo=$(repository "$1")
    names=$(docker image inspect --format '{{.Id}}{{range .RepoDigests}} {{.}}{{end}}' "${2:-$1}") || return 1
    for name in $names; do
        if [[ $name == "$repo@"* && $repo != *-local ]]; then
            printf '%s' "$name"
            return 0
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
        details=$(docker inspect --format '{{.Config.Image}} {{.Image}}' "$container") || continue
        read -r reference image <<< "$details"
        name=$(image_name "$reference" "$image" 2>/dev/null) || continue
        # Another download can take the digest from an image that is still in use.
        if [[ $name == sha256:* && $reference != *-local:* && $reference != sha256:* ]]; then
            reference=$(repository "$reference")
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

# Every session that the installer opens has this name, so a later command finds what a killed
# one left. The services do not use it. None of these sessions waits long for a lock. A job sets
# that limit itself, and one of an older image can wait until its time in run_job ends.
session_name=(--env PGAPPNAME=bunny-ui-installer)
own_session=("${session_name[@]}" --env 'PGOPTIONS=-c lock_timeout=30s')

query() {
    timeout --foreground 60 "${compose[@]}" exec "${own_session[@]}" -T database psql -U bunnyui -d bunnyui --no-psqlrc -Atc "$1"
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
            return 0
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
    local file=$1 schema=$2 found
    shift 2
    "${compose[@]}" exec "${own_session[@]}" -T database pg_dump -U bunnyui -d bunnyui --lock-wait-timeout=30s \
        --schema=public --format=custom --no-owner --no-acl "$@" > "$file.partial" &&
        sync -- "$file.partial" &&
        "${compose[@]}" exec -T database pg_restore --file=/dev/null < "$file.partial" &&
        found=$(archive_schema "$file.partial") && [[ $found == "$schema" ]] &&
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

# A backup with a version can undo the next change. Any other leaves the one before in place. So
# does the backup of a version that never started completely, because nobody wants to return to it.
remember_backup() {
    [[ -n ${version[app]:-} ]] || return 0
    [[ ! -s $state/last-backup || ${version[app]} == "${previous[app]:-${version[app]}}" ]] || return 0
    printf '%s\n' "$backup_dir" > "$state/last-backup"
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
    timeout --foreground 1800 "${compose[@]}" run "${session_name[@]}" --rm --no-deps -T migrate "$1" < /dev/null && return 0
    remove_jobs
    return 1
}

running_services() {
    docker ps --quiet --filter "label=com.docker.compose.project=$BUNNY_UI_PROJECT" \
        --filter 'label=com.docker.compose.oneoff=False'
}

# Stop everything that can use the database. Services of a newer version count too, so this
# does not ask the Compose files.
stop_running() {
    local list container service others=()
    list=$(docker ps --no-trunc --filter "label=com.docker.compose.project=$BUNNY_UI_PROJECT" \
        --format '{{.ID}} {{.Label "com.docker.compose.service"}}') || return 1
    while read -r container service; do
        [[ -z $container || $service == database ]] || others+=("$container")
    done <<< "$list"
    if (( ${#others[@]} )); then
        docker stop -t 35 "${others[@]}" > /dev/null || return 1
    fi
    remove_jobs
}
# A job that ends at this moment can be gone before Docker stops or removes it. Then try once more.
stop_all() {
    stop_running 2> /dev/null || { sleep 5 && stop_running; }
}

# The server can still work on the last statement of a program that is gone.
end_sessions() {
    query "SELECT count(pg_terminate_backend(pid)) FROM pg_stat_activity
        WHERE datname = current_database() AND pid <> pg_backend_pid()" > /dev/null
}

is_unfinished() {
    is_interrupted || [[ -e $state/update.first || -e $state/restore-pending ]]
}

end_own_sessions() {
    local left
    for _ in {1..10}; do
        left=$(query "SELECT count(pg_terminate_backend(pid)) FROM pg_stat_activity
            WHERE application_name = 'bunny-ui-installer' AND pid <> pg_backend_pid()") || return 1
        [[ $left != 0 ]] || return 0
        sleep 1
    done
    return 1
}

# A program in the database container goes on after the command that started it was killed, and
# its locks would block every other one. The caller holds the lock of the installation, so nothing
# of this is in use. This comes before the first question to the database.
end_leftovers() {
    local database
    database=$(docker ps --quiet --filter "label=com.docker.compose.project=$BUNNY_UI_PROJECT" \
        --filter label=com.docker.compose.service=database) || return 1
    [[ -n $database ]] || return 0
    if is_unfinished; then remove_jobs 2> /dev/null || { sleep 5 && remove_jobs; } || return 1; fi
    if end_own_sessions && { ! is_unfinished || (read_data_state) 2> /dev/null; }; then return 0; fi
    is_unfinished || return 1
    printf 'The database still works for a command that was cut off, so BunnyUI restarts the database.\n'
    docker restart "$database" > /dev/null || return 1
    for _ in {1..30}; do
        if end_own_sessions 2> /dev/null; then return 0; fi
        sleep 2
    done
    return 1
}

fail_no_answer() {
    fail "The database does not answer. Nothing has changed. Restart it, and then try again: docker restart $BUNNY_UI_PROJECT-database-1"
}

# Whether a container is still getting ready, and none has stopped or started again.
is_getting_ready() {
    local states id service count started status health ready=1
    states=$(container_states) || return 1
    while read -r id service count started status health; do
        case "$status $count $health" in
            exited\ * | running\ *\ healthy | 'running 0 ') ;;
            'running 0 starting' | 'running 0 unhealthy') ready=0 ;;
            *) return 1 ;;
        esac
    done <<< "$states"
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

# The ID, service, restarts, start, state, and health of every container.
container_states() {
    local list
    list=$(docker ps --all --quiet --filter "label=com.docker.compose.project=$BUNNY_UI_PROJECT" \
        --filter 'label=com.docker.compose.oneoff=False') || return 1
    # shellcheck disable=SC2086 # One ID on each line.
    docker inspect --format '{{.ID}} {{index .Config.Labels "com.docker.compose.service"}} {{.RestartCount}} {{.State.StartedAt}} {{.State.Status}}{{if .State.Health}} {{.State.Health.Status}}{{end}}' $list
}

# A program can be healthy for some seconds and then stop, again and again. So look again when
# the newest container is this old. Where nothing has just started, this takes no time.
steady_seconds=20
keeps_running() {
    local before after line id service restarts started status health now age wait=0
    local -A seen=()
    before=$(container_states) || return 1
    now=$(date +%s)
    while read -r id service restarts started status health; do
        [[ -n $status ]] || continue
        seen[$id]="$service $restarts $started $status${health:+ $health}"
        [[ $status == running ]] || continue
        age=$((now - $(date --date "$started" +%s)))
        if (( steady_seconds - age > wait )); then wait=$((steady_seconds - age)); fi
    done <<< "$before"
    # The clock of the computer can have changed.
    sleep "$(( wait < steady_seconds ? wait : steady_seconds ))"
    after=$(container_states) || return 1
    while read -r id line; do
        read -r service restarts started status health <<< "$line"
        case "$status $health" in
            'running ' | 'running healthy') [[ ${seen[$id]:-} == "$service $restarts $started "* ]] || return 1 ;;
            # A service that is not part of this start.
            exited\ * | created\ *) [[ ${seen[$id]:-} == "$line" ]] || return 1 ;;
            *) return 1 ;;
        esac
        unset "seen[$id]"
    done <<< "$after"
    # A container that ran and is gone does not run on.
    for line in "${seen[@]}"; do [[ ! $line =~ \ running(\ |$) ]] || return 1; done
}

# Say which services did not work in this start, with the end of their logs.
show_failures() { # SECONDS SINCE 1970
    local states id service restarts started status health
    states=$(container_states) || return 0
    while read -r id service restarts started status health; do
        case "$restarts $status $health" in '0 running ' | '0 running healthy' | *' exited '* | *' created '*) continue ;; esac
        # It was started again before, and works now.
        if [[ "$status $health" == 'running healthy' ]] && (( $(date --date "$started" +%s) < $1 )); then continue; fi
        printf '\nThe service %s does not work. It was started again %s times. Its last lines:\n' "$service" "$restarts" || true
        docker logs --tail 10 "$id" 2>&1 || true
    done <<< "$states" >&2
}

# One early stop is allowed, if everything keeps running after it.
up_and_stay() {
    up_and_wait "$@" && { keeps_running || { up_and_wait "$@" && keeps_running; }; }
}

# Start the app alone. Only when it works, start what receives and sends.
start_services() {
    local begin
    begin=$(date +%s)
    if start_each "$@"; then return 0; fi
    show_failures "$begin"
    return 1
}

start_each() {
    # A new installation has no network yet, and a proxy needs its address.
    if [[ ${settings[BUNNY_UI_TRUSTED_PROXY_IPS]:-} == host && -z $BUNNY_UI_TRUSTED_PROXY_IPS ]]; then
        "${compose[@]}" create --no-build app || return 1
        find_proxy
    fi
    if [[ $finishing == false ]]; then
        up_and_wait --no-deps app || return 1
    else
        # After this stage, nothing returns by itself, so the full copy has no more use.
        up_and_stay --no-deps app || return 1
        journal[stage]=3
        write_values "$state/update" journal || return 1
        drop_copy
    fi
    up_and_stay "$@" && rm -f -- "$state/stopped"
}

start_containers() { # IDS
    # shellcheck disable=SC2086 # One ID on each line.
    [[ -z $1 ]] || docker start $1 > /dev/null
}

# After a command that changed nothing: BunnyUI may have been off before it, too.
say_as_before() {
    if [[ -n $("${compose[@]}" ps --quiet app 2> /dev/null) ]]; then
        printf 'Nothing has changed, and BunnyUI runs as before.'
    else
        printf 'Nothing has changed. BunnyUI is off, as before. To start it, run: %s up' "$self"
    fi
}

# Start what ran before stop_and_save, and return 1 if that does not work.
start_again() {
    # A stop that was cut off can still go on in Docker, so let it end first.
    stop_all || true
    if start_containers "$were_running"; then
        rm -f -- "$state/stopped"
        return 0
    fi
    printf 'BunnyUI did not start again. To start it, run: %s up\n' "$self" >&2 || true
    return 1
}

# Ctrl+C, a closed window, or another signal came after stop_and_save began.
stop_signals=(INT TERM HUP QUIT PIPE)
catch_signals() {
    exec {messages}>&2
    trap interrupted "${stop_signals[@]}"
}
interrupted() {
    trap '' "${stop_signals[@]}"
    # The command that the signal cut off can have its errors hidden, and this needs to be seen.
    exec 2>&"$messages"
    # A restore that has begun says itself how it goes on.
    reject_pending_restore
    if [[ $changing == true ]]; then
        stop_all || true
        fail "This command was interrupted, and BunnyUI is stopped. To start it, run: $self up"
    fi
    [[ -z $backup_dir || -e $backup_dir/database.dump ]] || rm -rf -- "$backup_dir"
    if start_again; then fail "This command was interrupted. $(say_as_before)"; fi
    fail 'This command was interrupted. The data has not changed.'
}

# Stop everything, save the data, and note the backup. So nothing is received that the backup
# does not have. If a step fails, start what ran before, and return 1. The file "stopped" stays
# until BunnyUI runs again, because nothing can catch a power failure.
stop_and_save() { # COMMAND THAT NOTES IT
    local were_running
    were_running=$(running_services) || return 1
    { : > "$state/stopped" && sync -- "$state/stopped" "$state"; } || return 1
    backup_dir=
    changing=false
    catch_signals
    if stop_all && make_backup "$HOME" "$schema" && "$1"; then
        changing=true
        return 0
    fi
    start_again || true
    trap - "${stop_signals[@]}"
    return 1
}

# An update that was to repair a version does not work either. The way back leads to the last version
# that worked, so name the way to the version and the data just before this update too.
mention_newest_data() {
    [[ $finishing == true && -e $state/update.first ]] || return 0
    local way
    if [[ -n ${journal[backup]:-} ]]; then
        way=$(restore_command "${journal[backup]}")
    else
        local -A previous=()
        read_values "$state/update.first" previous
        way=$(start_command)
    fi
    printf 'To return only to the data from just before this update, run this, and update when a newer release exists: %s\n' "$way" >&2
}

# Start the chosen version. Data never moves to a newer version without a backup.
start() {
    local facts saved='' reason
    start_database || fail 'The database did not start. The lines above say why.'
    end_leftovers || fail_no_answer
    # A job of a command that was killed can still work on the database.
    if [[ -e $state/stopped ]] && ! { stop_all && end_sessions; }; then
        fail "BunnyUI could not be stopped. Try again with: $self up"
    fi
    read_data_state || fail_no_answer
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
        mention_newest_data
        [[ -n $saved ]] || fail "BunnyUI could not prepare its database. The lines above say why. Try again with: $self up"
        reason='The change of the database failed, and BunnyUI is stopped.'
        if [[ -z ${version[app]:-} ]] || ! way_back; then
            fail "$reason Your data is saved in $saved. Try again with: $self up"
        fi
        fail "$reason To return to the version and the data from before, run: $back"
    fi
    # A service that is no longer wanted goes, and its port with it.
    if ! start_services --remove-orphans "$@"; then
        mention_newest_data
        reason='BunnyUI did not start. The lines above say why. If its port is already taken, set another one, such as BUNNY_UI_APP_PORT=4190, and start again.'
        if [[ $after_return == true ]]; then
            reason="The update did not work. The version from before is back, with all its data. $reason"
        fi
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
    [[ $(query 'SELECT count(*) FROM auth_owner' 2>/dev/null) == 0 ]]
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
remember_settings() {
    if (( ${#settings[@]} )) || [[ -e $state/settings ]]; then
        write_values "$state/settings" settings
    fi
    forget_result
    forget_button
}

remember() {
    remember_settings
    record_installed
    drop_journal
    trap - "${stop_signals[@]}"
}

# Say what is missing before anything is downloaded. A command with sudo is only printed.
# The units of the update button need the endpoint too.
check_docker() {
    local socket start='sudo systemctl start docker'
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
    if architecture=$(docker version --format '{{.Server.Arch}}' 2> /dev/null); then return 0; fi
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
    local port=${BUNNY_UI_APP_PORT:-4180} other
    [[ -z $("${compose[@]}" ps --quiet app) ]] || return 0
    if (exec 3<> "/dev/tcp/127.0.0.1/$port") 2> /dev/null; then
        other=$((port > 65525 ? port - 10 : port + 10))
        fail "Port $port is taken. Run: BUNNY_UI_APP_PORT=$other $self up"
    fi
}

# The part after # stays in the browser, and the page takes the token from it.
invite_owner() {
    local token link
    # An update and the update button write to a log, and the token has no place there.
    if [[ -v BUNNY_UI_UPDATE_RUN || -n ${BUNNY_UI_BUTTON_RUN:-} ]]; then
        printf 'BunnyUI is ready at %s\n' "$(address)"
        printf 'To see the token that creates your owner account, run: %s setup-token\n' "$self"
        return 0
    fi
    token=$(<"$BUNNY_UI_SECRET_DIR/setup_token")
    if [[ $BUNNY_UI_FIXTURE_MODE == true ]]; then
        printf 'BunnyUI is ready at %s\n' "$(address)"
        printf 'To create your owner account, use this setup token: %s\n' "$token"
        return 0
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
        return 0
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

# A power failure while Docker removes a container can leave a part of it. Docker then lists it, but
# cannot start or remove it, also after a restart, and Compose fails on it. So its directory has to go.
reject_lost_container() { # COMMAND
    local lost id rest='' root_dir stop='sudo systemctl stop docker.socket docker' remove='sudo rm'
    lost=$(list_containers) || fail 'Docker does not list its containers. Nothing has changed.'
    lost=$(sed -nE 's/^([0-9a-f]{64}) *$/\1/p' <<< "$lost")
    [[ -n $lost ]] || return 0
    root_dir=$(docker info --format '{{.DockerRootDir}}')
    for id in $lost; do printf -v rest '%s %q' "$rest" "$root_dir/containers/$id"; done
    if [[ $endpoint == unix:///run/user/* ]]; then
        stop='systemctl --user stop docker'
        remove='rm'
    fi
    fail "Docker has lost a part of an old container, most likely in a power failure, and BunnyUI cannot start until the rest of it is gone. Your data is safe, and nothing has changed. This removes the rest, and stops all containers on this computer for a moment: $stop && $remove -r --$rest && ${stop/stop*/start docker} && $1"
}

# Read the state of an update that has not ended.
# Say whether this installer can read the notes of an update: good, newer, or damaged. The last
# line is the stage, so a file that was cut off does not have it.
judge_journal() {
    if grep -aExq 'format=[0-9]{1,4}' "$state/update" && ! grep -aFxq "format=$update_format" "$state/update"; then
        echo newer
    elif grep -aFxq "format=$update_format" "$state/update" && grep -aExq 'stage=[0-3]' "$state/update" &&
        { grep -aFxq stage=0 "$state/update" || grep -aq '^app=' "$state/update"; } &&
        (BUNNY_UI_REPORT='' && declare -A found=() && read_values "$state/update" found) 2> /dev/null; then
        echo good
    else
        echo damaged
    fi
}

# A dump gets its name only after it was read completely.
is_backup() { # DIRECTORY
    [[ -f $1/database.dump && $(head -c 5 -- "$1/database.dump" | tr -d '\0') == PGDMP ]]
}

# The command that goes on without the damaged notes of an update.
leave_journal() {
    local backup='' directory what='the version and the data'
    if [[ -s $state/last-backup ]]; then backup=$(tr -d '\0' < "$state/last-backup"); fi
    if is_backup "$backup"; then
        printf 'To return to the version and the data of the last backup, run: %s' "$(restore_command "$backup")"
        return 0
    fi
    backup=
    for directory in "$HOME"/bunny-ui-backup.*; do
        if is_backup "$directory" && [[ -z $backup || $directory/database.dump -nt $backup/database.dump ]]; then
            backup=$directory
        fi
    done
    if [[ -n $backup ]]; then
        grep -sq '^app=' "$backup/version" || what='the data'
        printf 'The last backup of this installation is not known. The newest one in %s can be from another installation, and would replace your data. Only if you know that it is from this one, and to return to %s in it, run: %s' \
            "$HOME" "$what" "$(restore_command "$backup")"
    else
        printf 'There is no backup in %s. If you have one in another place, run restore with it. If not, start the installed version: mv %q %q && %s up' \
            "$HOME" "$state/update" "$state/update.damaged" "$self"
    fi
}

# Without the notes, nobody knows whether all files were replaced. So name those that differ.
name_changed_files() {
    local files
    files=$(repo diff --name-only HEAD -- deploy 2> /dev/null) && [[ -n $files ]] || return 0
    printf 'These files are not as in the release: %s. If you did not change them, run this afterward: git -C %q checkout HEAD -- deploy\n' \
        "${files//$'\n'/, }" "$root"
}

load_journal() {
    [[ -e $state/update ]] || return 0
    case $(judge_journal) in
        newer)
            fail "An installer of another version began an update, and left $state/update. Nothing has changed. To finish the update, get the newest files with git pull, and then run: $self up"
            ;;
        damaged)
            # A restore replaces the update, so it does not need the notes.
            [[ $command != restore ]] ||
                { journal_damaged=true && name_changed_files && return 0; }
            fail "An update was interrupted, and its notes in $state/update are damaged. $(leave_journal)"
            ;;
    esac
    # An update that had changed nothing yet was to repair this version, which is still in use.
    if [[ -e $state/update.first ]] && grep -Fxq stage=0 "$state/update"; then
        put_back_journal
        drop_copy
    elif cmp --silent -- "$state/update.first" "$state/update"; then
        # That update was cut off before it began.
        rm -f -- "$state/update.first"
    fi
    [[ ! -e $state/update ]] || read_values "$state/update" journal
}

# End an update that did not work. If it was to repair a version, that one is still not complete.
put_back_journal() {
    if [[ -e $state/update.first ]]; then
        mv -- "$state/update.first" "$state/update"
    else
        rm -f -- "$state/update"
    fi
    sync -- "$state"
}

# This full copy also holds text that waits to be sent.
drop_copy() {
    rm -f -- "$state/update.dump" "$state/update.dump.partial"
}

drop_journal() {
    rm -f -- "$state/update.first"
    put_back_journal
    drop_copy
}

# Say what a command that was cut off has left behind.
mention_interruption() {
    is_interrupted || [[ -e $state/restore-pending ]] || return 0
    # A command that still works on it holds the lock.
    flock --nonblock "$state/install.lock" true || return 0
    case "$command" in
        # These say the rest themselves.
        backup | update | restore) [[ ! -e $state/restore-pending ]] || return 0 ;;
    esac
    if [[ -e $state/restore-pending ]]; then
        (BUNNY_UI_REPORT='' && reject_pending_restore) || true
    elif [[ -e $state/update && $(judge_journal) != good ]]; then
        # The other two say it themselves.
        [[ $command == update || $command == restore ]] || (BUNNY_UI_REPORT='' && load_journal) || true
    elif [[ -e $state/update ]]; then
        printf 'An update was interrupted. To finish it, run: %s up\n' "$self" >&2
    else
        printf 'BunnyUI was stopped for a change that did not finish. To start it, run: %s up\n' "$self" >&2
    fi
}

has_database() {
    docker volume inspect "${BUNNY_UI_PROJECT}_database" > /dev/null 2>&1
}

# What Git leaves running in the background must not keep a lock of the installer. By default, Git
# does not wait until all that it writes is safe from a power failure.
repo() {
    GIT_TERMINAL_PROMPT=0 git -C "$root" -c core.fsync=all "$@" < /dev/null 8>&- 9>&-
}

# Run Git for the files that the update changes.
in_changed() { # GIT_COMMAND...
    repo diff --name-only --no-renames -z "${journal[from]}" "${journal[commit]}" |
        (cd -- "$root" && xargs -0 -r git -c core.fsync=all --literal-pathspecs "$@" --) 8>&- 9>&-
}

# Remove the locks that Git commands left before this computer started. They belong to no command
# any more. One can also seem to come from the future, where no battery keeps the clock.
drop_old_locks() {
    local started
    started=$(sed -n 's/^btime //p' /proc/stat) && [[ -n $started ]] || return 0
    find "$(repo rev-parse --absolute-git-dir)" -name objects -prune -o \
        -type f -name '*.lock' ! -name bunny-ui.lock \( ! -newermt "@$started" -o -newermt now \) \
        -exec rm -f -- {} + || true
}

is_git_locked() {
    [[ -e $(repo rev-parse --absolute-git-dir)/index.lock ]]
}

# Whether Git can read its index. A power failure can leave it empty or cut off.
is_index_whole() {
    [[ -s $(repo rev-parse --absolute-git-dir)/index ]] && repo ls-files > /dev/null 2>&1
}

# The files of the update that are not exactly as in a commit. This leaves the index of Git alone,
# and reads each file: after a power failure, one can have lost its text but not its size and time.
unlike() { # COMMIT
    local -x GIT_INDEX_FILE=$state/update.index
    local status=0
    rm -f -- "$GIT_INDEX_FILE" "$GIT_INDEX_FILE.lock"
    { repo read-tree "$1" && in_changed ls-files --modified --deleted --others | LC_ALL=C sort -u; } || status=1
    rm -f -- "$GIT_INDEX_FILE"
    return "$status"
}

# Whether the files of the update are those of the present commit. Git can be cut off in the
# middle of a move. The update has checked that none of these files had changes of their own.
are_files_whole() {
    local added changed
    [[ -n ${journal[from]:-} ]] || return 0
    if is_git_locked || ! is_index_whole; then return 1; fi
    in_changed diff --quiet HEAD && added=$(in_changed ls-files --others) && [[ -z $added ]] || return 1
    # Without room for this check, the answer of Git counts.
    changed=$(unlike HEAD) || return 0
    [[ -z $changed ]]
}

# Whether a file of the update is gone, empty, or only zeros, as a power failure leaves it. Then it
# holds no work of a person.
is_lost() { # FILE
    # Git quotes an unusual name, and then this looks at the wrong place.
    [[ $1 != '"'* && ! -L $root/$1 ]] || return 1
    [[ -e $root/$1 ]] || return 0
    [[ -f $root/$1 && -r $root/$1 ]] && ! LC_ALL=C grep -qzm 1 . "$root/$1"
}

# Replace the files of the update by those of a commit. Git would write them in place, and a power
# failure would leave them empty, with this installer among them. So each one is first safe on the
# disk, and then takes the place of the old one at once.
place_files() { # COMMIT
    local -x GIT_INDEX_FILE=$state/update.index
    local new status=0
    new=$(repo rev-parse --absolute-git-dir)/bunny-ui.files
    rm -rf -- "$new" "$GIT_INDEX_FILE" "$GIT_INDEX_FILE.lock"
    { mkdir -- "$new" && repo read-tree "$1" && write_files && swap_files; } || status=1
    rm -rf -- "$new" "$GIT_INDEX_FILE"
    return "$status"
}

write_files() {
    in_changed ls-files -z |
        (cd -- "$root" && git checkout-index -z --stdin --prefix="$new/") 8>&- 9>&- &&
        sync --file-system -- "$new"
}

swap_files() {
    local file
    # What the commit does not have goes first, because a folder can take the place of a file.
    while IFS= read -r -d '' file; do
        rm -f -- "$root/$file" || return 1
        (cd -- "$root" && rmdir --parents -- "$(dirname -- "$file")") 2>/dev/null || true
    done < <(in_changed ls-files --others -z)
    while IFS= read -r -d '' file; do
        mkdir -p -- "$(dirname -- "$root/$file")" && mv -fT -- "$new/$file" "$root/$file" || return 1
    done < <(cd -- "$new" && find . ! -type d -printf '%P\0')
    sync --file-system -- "$root" || true
}

# Bring files that were moved only in part back to the present commit, if each of them is lost or
# exactly as in one of the two commits. Any other file can hold the work of a person, so this
# returns 1.
# Without room it returns 2, because Git would leave cut files.
mend_files() {
    local head old new strange file
    if are_files_whole; then return 0; fi
    if is_git_locked; then return 1; fi
    if full_disk "$root" "$state" > /dev/null; then return 2; fi
    # A new index changes no file.
    is_index_whole || { rm -f -- "$(repo rev-parse --absolute-git-dir)/index" && repo reset --quiet; } || return 1
    head=$(repo rev-parse HEAD)
    [[ $head == "${journal[from]}" || $head == "${journal[commit]}" ]] || return 1
    old=$(unlike "${journal[from]}") && new=$(unlike "${journal[commit]}") || return 1
    strange=$(LC_ALL=C comm -12 <(printf '%s\n' "$old") <(printf '%s\n' "$new"))
    while IFS= read -r file; do
        [[ -z $file ]] || is_lost "$file" || return 1
    done <<< "$strange"
    place_files HEAD && in_changed reset --quiet HEAD && are_files_whole
}

# The command that puts all other changes aside. Git keeps them.
mend_command() {
    local index
    index=$(repo rev-parse --absolute-git-dir)/index
    [[ ! -e $index.lock ]] || printf 'rm -f %q && ' "$index.lock"
    is_index_whole || printf 'rm -f %q && git -C %q reset --quiet && ' "$index" "$root"
    printf 'git -C %q stash --include-untracked' "$root"
}

# Two installations can share these files. An installer that runs itself again keeps the lock.
lock_checkout() {
    local lock
    lock=$(repo rev-parse --absolute-git-dir)/bunny-ui.lock
    [[ /proc/self/fd/8 -ef $lock ]] || exec 8>"$lock"
    flock --nonblock 8 || fail 'Another installation updates these files now. Try again when it has finished.'
    drop_old_locks
}

reject_mixed_files() {
    [[ -n ${journal[from]:-} ]] || return 0
    lock_checkout
    local status=0 next="$self $command" mixed='An update was interrupted while it replaced the files of BunnyUI, and nothing was started.'
    (( ${#arguments[@]} == 0 )) || printf -v next '%s%s' "$next" "$(printf ' %q' "${arguments[@]}")"
    mend_files || status=$?
    case $status in
        0) ;;
        2) fail "$mixed Then run: $next" ;;
        *) fail "$mixed To repair them, run: $(mend_command) && $next" ;;
    esac
}

# Either all files change, or a start mends them. Other changes of a person stay, also those that
# are ready for a commit.
move_files() { # COMMIT
    local head
    head=$(repo rev-parse HEAD) && are_files_whole || return 1
    if [[ $head != "${journal[from]}" && $head != "${journal[commit]}" ]]; then
        # A person has moved the files to another version in between.
        repo merge --quiet --ff-only "$1" || return 1
        sync --file-system -- "$root" || true
        return 0
    fi
    place_files "$1" && in_changed reset --quiet "$1" && repo update-ref -m 'BunnyUI update' HEAD "$1" "$head"
}

# Continue the update that was interrupted, with its own files.
finish_files() {
    reject_mixed_files
    [[ -n ${journal[from]:-} ]] || return 0
    repo merge-base --is-ancestor "${journal[commit]}" HEAD && return 0
    if full_disk "$root" > /dev/null; then fail "The update cannot go on. Then run: $self up"; fi
    if ! move_files "${journal[commit]}"; then
        reject_mixed_files
        fail "Git could not replace the files of BunnyUI. The lines above say why. Then run: $self up"
    fi
    exec "${again[@]}" up "${arguments[@]}"
}

check_checkout() {
    command -v git > /dev/null || fail 'The update needs Git.'
    local answer
    answer=$(LC_ALL=C repo rev-parse --show-toplevel 2>&1) || true
    [[ $answer != *'dubious ownership'* ]] ||
        fail "The folder $root belongs to another account, so Git does not use it. Nothing has changed. Make your account its owner, and then try again."
    [[ $answer == "$root" ]] ||
        fail 'The update needs a folder that was made with git clone. Nothing has changed.'
    [[ $(repo symbolic-ref --quiet HEAD) == refs/heads/main ]] ||
        fail 'This folder does not follow new versions, so nothing has changed. To follow them, run: git remote set-branches --add origin main && git fetch origin && git switch main'
    lock_checkout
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
        if repo merge-base --is-ancestor "$1" HEAD; then return 0; fi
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
    local files=$state/update.files image images reason
    rm -rf -- "$files"
    mkdir -- "$files"
    images=$(repo archive "$1" deploy | tar --extract --directory "$files" &&
        BUNNY_UI_REPORT='' BUNNY_UI_IMAGE=$new_app BUNNY_UI_PUBLISHER_IMAGE=$new_publisher \
            "${again[@]:0:${#again[@]} - 1}" "$files/deploy/compose.sh" config --images) || {
        # A full disk can be the reason, and has more room after the next line.
        reason=$(name_full_disk)'The files of the new version do not work here. The lines above say why. Nothing has changed.'
        rm -rf -- "$files"
        fail "$reason"
    }
    rm -rf -- "$files"
    mapfile -t images <<< "$(sort -u <<< "$images")"
    for image in "${images[@]}"; do
        docker image inspect "$image" > /dev/null 2>&1 || pull "$image"
    done
}

# Count what the update needs on a disk. Several places can share one. Reads the output of df.
need_space() { # PLACE KIB_FOR_DATA KIB_TO_SPARE
    local disk free
    read_space || fail "BunnyUI cannot see how much space is free for $1. Nothing has changed."
    rooms[$disk]=$free
    data[$disk]=$(( ${data[$disk]:-0} + $2 ))
    (( ${spare[$disk]:-0} >= $3 )) || spare[$disk]=$3
    [[ ${owners[$disk]:-Docker} != Docker ]] || owners[$disk]=$1
}

# Before the download, the images need room. Before a change of the data, the backup and the full
# copy need the size of the database at most, and the change itself needs twice that.
check_space() { # images|data
    local disk place need data_size=0 spare_docker=$(( 2 * 1024 * 1024 ))
    local -A rooms=() data=() spare=() owners=()
    if [[ $1 == data ]]; then
        data_size=$(query "SELECT pg_database_size('bunnyui') / 1024") || fail_no_answer
        spare_docker=$(( 512 * 1024 ))
    fi
    need_space Docker $(( 2 * data_size )) "$spare_docker" \
        < <("${compose[@]}" exec -T database df -Pk /var/lib/postgresql)
    for place in "$HOME" "$state"; do
        need_space "$place" "$data_size" $(( 512 * 1024 )) < <(df -Pk -- "$place")
    done
    need_space "$root" 0 $(( 512 * 1024 )) < <(df -Pk -- "$root")
    for disk in "${!rooms[@]}"; do
        need=$(( data[$disk] + spare[$disk] ))
        (( rooms[$disk] >= need )) ||
            fail "The disk of ${owners[$disk]} needs $(( need / 1024 )) MiB of free space for a safe update, and has $(( rooms[$disk] / 1024 )) MiB. Nothing has changed."
    done
}

# Whether a release is newer. A test version such as v1.2.0-rc1 comes before v1.2.0.
is_newer() { # NEW OLD
    [[ $1 != "$2" && $(printf '%s\n' "$1" "${2%%-*}" | sort --version-sort | tail -n 1) == "$1" ]]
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
    if start_containers "$containers"; then
        put_back_journal
        drop_copy
        fail "$1 $(say_as_before)"
    fi
    fail "$1 The data has not changed, but BunnyUI did not start again. To start it, run: $self up"
}

# Put the files and the data from before the update back. Every step can be repeated, because
# nothing starts here. This sets back to the command for a person if a step fails.
undo_update() {
    local mixed=0 noted=true
    if [[ -n ${journal[backup]:-} ]]; then back=$(restore_command "${journal[backup]}"); else back="$self up"; fi
    journal[stage]=2
    # Without this note, the installer from before would try the new version again. So it does not
    # get its files back.
    write_values "$state/update" journal || noted=false
    stop_all || return 1
    mend_files || mixed=$?
    if (( mixed == 0 )) && [[ -n ${journal[from]:-} && $(repo rev-parse HEAD) == "${journal[commit]}" ]]; then
        if [[ $noted == true ]] && ! full_disk "$root" > /dev/null && move_files "${journal[from]}"; then
            # The installer that belongs to these files goes on.
            if [[ $command == up ]]; then
                unset BUNNY_UI_IMAGE BUNNY_UI_PUBLISHER_IMAGE
                exec "${again[@]}" up "${arguments[@]}"
            fi
        else
            printf 'The files stay new. The version from before works with them too.\n' || true
            mend_files || mixed=$?
        fi
    fi
    case $mixed in
        1) back="$(mend_command) && $back" ;;
        # As soon as there is room, a start mends the files itself, and the return goes on.
        2) back="$self up" ;;
    esac
    (( mixed == 0 )) && start_database && end_sessions && end_leftovers || return 1
    [[ -z ${journal[backup]:-} ]] || replace_data "$state/update.dump" || return 1
    run_job migrate || return 1
    # From here on, this is the installation from before, and the copy must not replace its data
    # again. An interrupted start goes on with the next one.
    if [[ ! -e $state/update.first ]]; then
        echo returned > "$state/stopped" && sync -- "$state/stopped" || return 1
    fi
    put_back_journal && ! grep -sqx stage=2 "$state/update"
}

returning='The new version does not work here. BunnyUI returns to the version from before.'
fail_return() {
    report back "$back"
    fail "The update did not work, and the return to the version from before did not work either. BunnyUI is stopped, and your data is safe. Run: $back"
}
returned='The update did not work. BunnyUI runs the version from before, with all its data.'

# Return to the version from before. This begins only before anything was received or sent.
return_to_old() {
    printf '\n%s\n' "$returning" || true
    undo_update || fail_return
    if [[ $unfinished == true ]]; then
        drop_copy
        if ! env -u BUNNY_UI_REPORT "${again[@]}" up; then
            way_back || true
            fail "The update did not work. The version from before is back with all its data, but a part of it still does not work.${back:+ To return to the last version that worked, run: $back}"
        fi
    else
        start_services --remove-orphans ||
            fail "The update did not work. The version and the data from before are back, but BunnyUI did not start. The lines above say why. Try again with: $self up"
        drop_journal
    fi
    report returned true
    fail "$returned"
}

# Return in a start, when the update that should do it is gone.
finish_return() {
    local -A first=()
    unset BUNNY_UI_PUBLISHER_IMAGE
    read_values "$state/update.first" first
    if [[ -n ${first[app]:-} ]]; then
        export BUNNY_UI_IMAGE=${first[app]}
        if [[ -n ${first[publisher]:-} ]]; then export BUNNY_UI_PUBLISHER_IMAGE=${first[publisher]}; fi
    elif [[ -z ${installed[app]:-} ]]; then
        fail "BunnyUI does not know the version from before. Nothing has changed. $(leave_journal)"
    fi
    [[ -z ${journal[from]:-} ]] || lock_checkout
    configure
    (BUNNY_UI_REPORT='' && get_images) ||
        fail "BunnyUI could not get the version from before. Nothing has changed. Try again with: $self up"
    backup_dir=
    changing=true
    catch_signals
    undo_update || fail_return
    unset BUNNY_UI_IMAGE BUNNY_UI_PUBLISHER_IMAGE
    BUNNY_UI_AFTER_RETURN=1 exec "${again[@]}" up "${arguments[@]}"
}

# Finish an update that was interrupted, and return if the new version does not work here. After
# stage 3, the start has said itself what to do.
finish_or_return() {
    local cut=false part=$state/update.report
    rm -f -- "$part"
    trap 'cut=true' "${stop_signals[@]}"
    if BUNNY_UI_UPDATE_RUN=1 BUNNY_UI_REPORT=$part "${again[@]}" up "${arguments[@]}"; then
        rm -f -- "$part"
        exit 0
    fi
    [[ $cut == false ]] || fail "This command was interrupted. To go on, run: $self up"
    if ! grep -sqx stage=1 "$state/update"; then
        [[ -z ${BUNNY_UI_REPORT:-} ]] || cat -- "$part" >> "$BUNNY_UI_REPORT" || true
        rm -f -- "$part"
        exit 1
    fi
    rm -f -- "$part"
    printf '\n%s\n' "$returning" || true
    finish_return
}

# No newer release can repair the version that is in use but not complete, so try to start it again.
finish_present() { # REASON
    printf '%s BunnyUI tries to start the present version again.\n' "$1"
    explained=true
    exec "${again[@]}" up
}

update() {
    local target commit name version_name old_name facts containers from new_app new_publisher=''
    # Whether the version in use has never started completely.
    local unfinished=false
    local -A found=()
    reject_pending_restore
    load_journal
    if [[ ${journal[stage]:-} == 3 ]]; then
        # It has received data, so nothing returns to the version before it. Look for a newer one.
        unfinished=true
        reject_mixed_files
    elif [[ -e $state/update ]]; then
        unset BUNNY_UI_IMAGE BUNNY_UI_PUBLISHER_IMAGE
        explained=true
        if [[ ${journal[stage]} != 0 ]]; then
            # This ends with the new version, or with the one from before.
            # Without a value, the variable only says that the output goes to a log.
            BUNNY_UI_UPDATE_RUN='' "${again[@]}" up || exit 1
            read_values "$state/installed" found
            [[ ${found[app]:-} != "${journal[app]}" ]] || exit 0
            fail "$returned"
        fi
        # The services were stopped, and nothing else. Start them, and then update.
        "${again[@]}" up || exit 1
        explained=false
    elif grep -sqx returned "$state/stopped"; then
        # A return was cut off in its last step, so the version from before comes first.
        env -u BUNNY_UI_IMAGE -u BUNNY_UI_PUBLISHER_IMAGE -u BUNNY_UI_REPORT "${again[@]}" up ||
            fail "The version from before did not start, so BunnyUI did not look for a new one. The lines above say why. Try again with: $self up"
    fi

    # Check everything first. Nothing changes in this part.
    check_checkout
    adopt_settings
    has_database || fail 'The database of this installation is missing. Does Docker use another context? Nothing has changed.'
    adopt_version
    [[ -n ${installed[app]:-} ]] ||
        fail "BunnyUI does not know which version made its data. Nothing has changed. First run: $self up"
    # The version from before stays the last one that worked.
    copy_values installed previous
    if [[ $unfinished == true ]]; then
        installed=([app]=${journal[app]})
        [[ -z ${journal[publisher]:-} ]] || installed[publisher]=${journal[publisher]}
    fi
    target=${BUNNY_UI_IMAGE:-}
    if [[ -z $target ]]; then
        [[ ${installed[app]} != sha256:* ]] ||
            fail "This version was built on this computer, so nothing has changed. To get newer files and build them, run: git -C $(printf %q "$root") pull && $self up --build"
        target=${installed[app]%@*}:latest
    fi
    name=${BUNNY_UI_PUBLISHER_IMAGE:-}
    unset BUNNY_UI_IMAGE BUNNY_UI_PUBLISHER_IMAGE
    get_image "${installed[app]}"
    check_phones
    configure
    check_phone_image
    if [[ -n ${BUNNY_UI_INSTALL_PUBLISHER_IMAGE:-} ]]; then get_image "$BUNNY_UI_INSTALL_PUBLISHER_IMAGE"; fi
    if ! { end_leftovers && read_data_state; } 2>/dev/null; then
        start_database || fail 'The database did not start. The lines above say why.'
        { end_leftovers && read_data_state; } || fail_no_answer
    fi
    [[ -n $schema ]] || fail "The database is empty. Nothing has changed. First run: $self up"
    check_space images

    keep_images
    if [[ $unfinished == true ]]; then
        # shellcheck disable=SC2030 # A failure here has another reason than the one of pull.
        (BUNNY_UI_REPORT='' && pull "$target") || finish_present 'BunnyUI cannot see whether a repaired version exists.'
    else
        pull "$target"
    fi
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
            [[ $unfinished == false ]] || finish_present 'No newer version with a repair exists yet.'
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
    if is_change_due "$facts"; then check_space data; fi

    # Stop, and save the data if the new version changes it.
    rm -f -- "$state/update.first"
    if [[ $unfinished == true ]]; then
        write_values "$state/update.first" journal || fail "Cannot write to $state. Nothing has changed."
    fi
    journal=([format]=$update_format [stage]=0)
    containers=$(running_services) ||
        fail 'Docker does not answer. Nothing has changed.'
    if ! write_values "$state/update" journal; then
        rm -f -- "$state/update.first"
        fail "Cannot write to $state. Nothing has changed."
    fi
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
    # The start above has printed the way back, so this is only for the report.
    # shellcheck disable=SC2031 # Subshells silence only their own report.
    [[ -z ${BUNNY_UI_REPORT:-} ]] || way_back || true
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
        return 0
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
    } 2>> "$state/restore.log" | "${compose[@]}" exec "${own_session[@]}" -T database psql -U bunnyui -d bunnyui \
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
    check_phones
    configure
    note_running
    get_images
    check_phone_image
    mkdir -p -- "$BUNNY_UI_RUNTIME_DIR"
    start_database || fail 'The database did not start. The lines above say why.'
    end_leftovers || fail_no_answer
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
        read_data_state || fail_no_answer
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
    [[ $journal_damaged == false ]] || mv -f -- "$state/update" "$state/update.damaged"
    drop_journal
    rm -f -- "$state/restore-pending" "$state/restore.log"
    sync -- "$state"
    start_services ||
        fail "The data is restored, but BunnyUI did not start. The lines above say why. Try again with: $self up"
    remember_settings
    trap - "${stop_signals[@]}"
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
    down | backup | update | restore | setup-token | ps | logs | config | exec) mention_interruption ;;
esac

case "$command" in
    up)
        check_host
        lock_installation
        check_fixture_mode
        reject_pending_restore
        reject_lost_container "$self up"
        adopt_settings
        if [[ $phones == off ]]; then
            unset 'settings[phones]'
        elif [[ -n $phones ]]; then
            settings[phones]=$phones
        fi
        check_phones
        load_journal
        # That start can lead to an older version, which may know nothing of Tailscale.
        if [[ $tailscale == true ]] && is_interrupted; then
            fail "An earlier command was interrupted. Nothing has changed. First run: $self up"
        fi
        if [[ -n ${installed[app]:-} ]] && ! has_database; then
            fail "The database of this installation is missing, and a start would make an empty one. Does Docker use another context? To begin again without the old data, remove $state/installed"
        fi
        if [[ $bluetooth == true && ! -S /run/dbus/system_bus_socket ]]; then
            fail 'This computer has no Bluetooth service. Install and start BlueZ, and then try again.'
        fi
        if [[ ! -e $BUNNY_UI_SECRET_DIR && $BUNNY_UI_FIXTURE_MODE == false ]]; then new=true; fi
        remember_radios
        if [[ -z ${BUNNY_UI_IMAGE:-} && $build_checkout == false ]]; then
            if [[ ${journal[stage]:-} == 2 ]]; then
                printf 'The return to the version from before was interrupted, and goes on now.\n'
                finish_return
            fi
            # This start ends a return, if nothing else began since.
            if [[ -n ${BUNNY_UI_AFTER_RETURN:-} ]] ||
                { [[ ! -e $state/update ]] && grep -sqx returned "$state/stopped"; }; then after_return=true; fi
            if [[ ${journal[stage]:-0} != 0 ]]; then
                finish_files
                [[ ${journal[stage]} != 1 || -n ${BUNNY_UI_UPDATE_RUN:-} ]] || finish_or_return
                finishing=true
                export BUNNY_UI_IMAGE=${journal[app]}
                if [[ -n ${journal[publisher]:-} ]]; then export BUNNY_UI_PUBLISHER_IMAGE=${journal[publisher]}; fi
            fi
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
        check_phone_image
        make_secrets
        start "$@"
        remember
        if [[ $after_return == true ]]; then
            report returned true
            printf '%s\n' "$returned"
        fi
        if is_other_version && way_back; then
            printf 'To return to the version from before, run: %s\n' "$back"
        elif [[ -n ${previous[app]:-} && -z ${BUNNY_UI_IMAGE:-} && $build_checkout == false ]]; then
            printf 'The version has not changed. To get the newest one, run: %s update\n' "$self"
        fi
        if [[ -n $phones && $phones != off ]]; then
            port=${BUNNY_UI_VIRTUAL_NODE_PORT:-4403}
            printf 'Warning: port %s on %s has no password and no encryption. While a phone connection is on, every device on this network can read the messages and channel keys of the radio, and send as the radio. Never forward this port from the internet.\n' "$port" "$phones"
            printf 'Next: open Settings, Phone app, and turn on your radio. In the Meshtastic app, connect to %s, port %s.\n' "$phones" "$port"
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
        reject_lost_container "$self update"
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
        if ! end_leftovers || ! read_data_state; then fail 'The backup failed. Is BunnyUI running?'; fi
        [[ -n $schema ]] || fail "The database is empty, so there is nothing to save. First run: $self up"
        make_backup "${1:-$HOME}" "$schema" || fail 'The backup failed. Is BunnyUI running?'
        ;;
    restore)
        (( $# == 1 )) || fail "Name one backup, such as: $self restore ~/bunny-ui-backup.Ab12Cd34"
        check_host
        lock_installation
        check_fixture_mode
        reject_lost_container "$(printf '%s restore %q' "$self" "$1")"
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
        rm -f -- "$state/stopped"
        remove_button
        rm -rf -- "$button_dir"
        ;;
    # Only the units of the button run this. Installed units keep the name for good.
    update-helper)
        case "${1:-}" in
            '') answer_button ;;
            ended) after_button ;;
            finish) finish_update ;;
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
