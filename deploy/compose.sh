#!/usr/bin/env bash
set -euo pipefail
umask 077

usage() {
    printf '%s\n' 'Usage: deploy/compose.sh [up | setup-token | ps | logs | down | config | exec]'
}

if [[ ${1:-} == --help || ${1:-} == -h ]]; then
    usage
    exit 0
fi

fail() {
    printf '%s\n' "$1" >&2
    exit 1
}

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
export BUNNY_UI_INSTALL_IMAGE=${BUNNY_UI_IMAGE:-bunny-ui-local:$BUNNY_UI_PROJECT}
if [[ ${BUNNY_UI_PUBLIC_ORIGIN:-} == https://* ]]; then
    export BUNNY_UI_ALLOW_INSECURE_HTTP=false
fi
unset BUNNY_UI_INSTALL_PUBLISHER_IMAGE
compose=(docker compose --project-name "$BUNNY_UI_PROJECT"
    --file "$deploy_dir/compose.yaml" --file "$deploy_dir/compose.install.yaml")

# A previous installation may already have names waiting for a publisher.
# Creating its private state directory records the operator's decision across restarts.
configure_publisher() {
    if [[ -d $BUNNY_UI_SECRET_DIR && ! -d $state/publisher && ${BUNNY_UI_ENABLE_PUBLISHER:-false} != true ]]; then
        return
    fi
    export BUNNY_UI_PUBLISHER_DIR="$state/publisher"
    local app_ref=${BUNNY_UI_IMAGE:-} repo tag
    if [[ -n ${BUNNY_UI_PUBLISHER_IMAGE:-} ]]; then
        BUNNY_UI_INSTALL_PUBLISHER_IMAGE=$BUNNY_UI_PUBLISHER_IMAGE
    elif [[ -z $app_ref ]]; then
        BUNNY_UI_INSTALL_PUBLISHER_IMAGE="bunny-ui-publisher-local:$BUNNY_UI_PROJECT"
    elif [[ $app_ref == *@* ]]; then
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

lock_installation() {
    mkdir -p -- "$state"
    [[ -O $state && $(stat -c %a -- "$state") == 700 ]] ||
        fail 'Use a private installation directory owned by this account.'
    exec 9>"$state/install.lock"
    flock 9
}

command=${1:-up}
if (( $# )); then shift; fi
# Every command that contacts an engine must use this installation's local host.
case "$command" in
    up | down | ps | logs | exec)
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
        lock_installation
        if [[ -e $BUNNY_UI_SECRET_DIR ]]; then
            mode="$BUNNY_UI_SECRET_DIR/fixture_mode"
            [[ -f $mode && $(<"$mode") == "$BUNNY_UI_FIXTURE_MODE" ]] ||
                fail 'Use the original fixture mode or choose a new installation directory.'
        fi
        configure_publisher
        if [[ -n ${BUNNY_UI_IMAGE:-} ]]; then
            docker pull --platform linux/amd64 "$BUNNY_UI_INSTALL_IMAGE"
        else
            build=(docker build --platform linux/amd64 --file "$deploy_dir/Dockerfile"
                --tag "$BUNNY_UI_INSTALL_IMAGE" "$root")
            "${build[@]}"
        fi
        if [[ -n ${BUNNY_UI_INSTALL_PUBLISHER_IMAGE:-} ]]; then
            if [[ -n ${BUNNY_UI_IMAGE:-} || -n ${BUNNY_UI_PUBLISHER_IMAGE:-} ]]; then
                docker pull --platform linux/amd64 "$BUNNY_UI_INSTALL_PUBLISHER_IMAGE"
            else
                docker build --platform linux/amd64 --tag "$BUNNY_UI_INSTALL_PUBLISHER_IMAGE" "$root/publisher"
            fi
            mkdir -p -- "$BUNNY_UI_PUBLISHER_DIR"/{sockets,state}
        fi
        if [[ ! -e $BUNNY_UI_SECRET_DIR ]]; then
            provision=(docker run --rm --interactive --network none --read-only
                --cap-drop ALL --security-opt no-new-privileges
                --user "$BUNNY_UI_UID:$BUNNY_UI_GID"
                --mount "type=bind,source=$state,target=/state"
                --entrypoint python "$BUNNY_UI_INSTALL_IMAGE"
                - /state "$BUNNY_UI_FIXTURE_MODE")
            "${provision[@]}" < "$deploy_dir/secret_files.py"
        fi
        mkdir -p -- "$BUNNY_UI_RUNTIME_DIR"
        "${compose[@]}" up --detach --no-build --wait --wait-timeout 120 "$@"
        printf 'BunnyUI is ready at %s\n' "${BUNNY_UI_PUBLIC_ORIGIN:-http://127.0.0.1:${BUNNY_UI_APP_PORT:-4180}}"
        printf '%s\n' 'For initial setup, use deploy/compose.sh setup-token.'
        ;;
    setup-token)
        cat -- "$BUNNY_UI_SECRET_DIR/setup_token"
        ;;
    down)
        [[ -d $state ]] || exit 0
        lock_installation
        configure_publisher
        exec "${compose[@]}" down "$@"
        ;;
    ps | logs | config | exec)
        configure_publisher
        exec "${compose[@]}" "$command" "$@"
        ;;
    *)
        usage
        exit 2
        ;;
esac
