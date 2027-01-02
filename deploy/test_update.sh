#!/usr/bin/env bash
# Can the people who have BunnyUI today update to this version, and keep all their data?
# This installs the present release, fills it with fictional data, and updates it with the command
# that a person types. Then it updates to releases that fail, and compares the data after each one.
#
#   test_update.sh PART                             build and test this checkout
#   test_update.sh PART APP_IMAGE PUBLISHER_IMAGE   test the images of a release that is not the latest yet
#
# PART is "returns", for releases that do not work and updates that are killed, "radios", for
# releases whose radios do not start and the release that repairs them, or "all".
# BUNNY_UI_TEST_FROM names the old release. The default is the latest one.
# It starts its own containers and registry on this computer, and removes them and their data.
set -Eeuo pipefail

here=$(cd -- "$(dirname -- "$0")" && pwd -P)
root=$(dirname -- "$here")
part=${1:-}
if [[ ! $part =~ ^(returns|radios|all)$ ]] || (( $# != 1 && $# != 3 )); then
    sed -n 2,12p "$0"
    exit 2
fi
shift
old=${BUNNY_UI_TEST_FROM:-latest}
port=${BUNNY_UI_TEST_PORT:-4232}
registry=127.0.0.1:${BUNNY_UI_TEST_REGISTRY_PORT:-4239}
registry_image=docker.io/library/registry@sha256:a3d8aaa63ed8681a604f1dea0aa03f100d5895b6a58ace528858a7b332415373
public=ghcr.io/nearlcrews
name=bunny-ui-update-test-$$
label=org.opencontainers.image
export DOCKER_CONFIG=${DOCKER_CONFIG:-$HOME/.docker}
work=$(mktemp -d)
export HOME=$work/home BUNNY_UI_STATE_DIR=$work/state GIT_CONFIG_GLOBAL=/dev/null
unset BUNNY_UI_IMAGE BUNNY_UI_PUBLISHER_IMAGE BUNNY_UI_ENABLE_PUBLISHER BUNNY_UI_APP_PORT \
    BUNNY_UI_PUBLIC_ORIGIN BUNNY_UI_TRUSTED_PROXY_IPS BUNNY_UI_VIRTUAL_NODE_PORT BUNNY_UI_REPORT BUNNY_UI_FIXTURE_MODE
mkdir -m 700 "$HOME" "$BUNNY_UI_STATE_DIR"
project=bunny-ui-$(printf '%s' "$BUNNY_UI_STATE_DIR" | sha256sum | cut -c 1-12)
checkout=$work/checkout

remove_all() {
    docker ps --all --quiet --filter "label=com.docker.compose.project=$project" | xargs -r docker rm --force --volumes
    docker rm --force --volumes "$name"
    docker volume ls --quiet --filter "label=com.docker.compose.project=$project" | xargs -r docker volume rm
    docker network ls --quiet --filter "label=com.docker.compose.project=$project" | xargs -r docker network rm
    docker image ls --format '{{.Repository}}:{{.Tag}}' | grep -e "^$registry/" -e "^$name-" -e ":$project\$" |
        xargs -r docker image rm --force
    # An image that was downloaded by its digest has no tag.
    docker image ls --digests --format '{{.Repository}}@{{.Digest}}' | grep "^$registry/.*@sha256:" |
        xargs -r docker image rm --force
    rm -rf -- "$work"
}
cleanup() {
    local status=$?
    set +e
    trap - ERR
    if (( status )); then
        printf -- '--- the last output\n' >&2
        tail -n 40 "$work/output" >&2
    fi
    kill_update
    remove_all > /dev/null 2>&1
    exit "$status"
}
trap cleanup EXIT
trap 'echo "Line $LINENO failed" >&2' ERR

step() { printf '\n== %s (%d s)\n' "$1" "$SECONDS"; }
ui() { "$checkout/deploy/compose.sh" "$@" > "$work/output" 2>&1 < /dev/null; }
says() { grep -Fq -- "$1" "$work/output" || { echo "Missing: $1" >&2; exit 1; }; }
is() { [[ $1 == "$2" ]] || { echo "Expected $2, and got $1" >&2; exit 1; }; }
data() { python3 "$here/update_data.py" --state "$BUNNY_UI_STATE_DIR" --port "$port" "$@"; }
releases() { "$here/fictional_releases.sh" "$work/releases" "$@"; }
release() { releases release "$1" "$2"; releases latest "$1"; } # VERSION KIND
label_of() { docker image inspect --format "{{index .Config.Labels \"$label.$2\"}}" "$1"; } # IMAGE NAME
# The version of a service that runs, as the image of its container says it.
runs() { docker inspect --format "{{.State.Status}} {{index .Config.Labels \"$label.version\"}}" "$project-$1-1"; }
sql() { docker exec "$project-database-1" psql -U bunnyui -d bunnyui -Atqc "$1"; }

# An update runs in a session of its own, with everything that it started.
kill_update() {
    local run
    for run in $(pgrep -f "$checkout/deploy/compose.sh update\$"); do
        if [[ $(ps -o sid= -p "$run" | tr -d ' ') == "$run" ]]; then
            pkill -KILL --session "$run" || true
        else
            # The line above can have ended it already.
            kill -KILL "$run" || true
        fi
    done
} 2>/dev/null
fails() { # an update that must not work
    if ui update; then echo 'This update must not succeed' >&2; exit 1; fi
}
is_changing() { # the migration of the update runs
    grep -q '^stage=1$' "$BUNNY_UI_STATE_DIR/update" 2>/dev/null &&
        grep -q migrate <<< "$(docker ps --no-trunc --filter "label=com.docker.compose.project=$project" \
            --filter label=com.docker.compose.oneoff=True --format '{{.Command}}')"
}
is_returning() { # the old data goes back into the database
    grep -q '^stage=2$' "$BUNNY_UI_STATE_DIR/update" 2>/dev/null && pgrep -f 'psql .*--file=-$' > /dev/null
}
# As a power failure does, end an update and what it started in containers, as soon as this is true.
cut_update() { # CONDITION
    local _ cut=false
    setsid "$checkout/deploy/compose.sh" update > "$work/output" 2>&1 < /dev/null &
    for _ in {1..6000}; do
        if "$1"; then
            cut=true
            break
        fi
        kill -0 "$!" 2>/dev/null || break
        sleep 0.05
    done
    kill_update
    wait "$!" 2>/dev/null || true
    # Some may be stopping already.
    while [[ -n $(docker ps --quiet --filter "label=com.docker.compose.project=$project") ]]; do
        docker ps --quiet --filter "label=com.docker.compose.project=$project" | xargs -r docker kill > /dev/null 2>&1 || true
    done
    # Nothing may end the work in secret, or the next start would prove nothing.
    if pgrep -f "$project.* (exec|run) |psql .*--file=-\$"; then
        echo 'A part of the update still runs' >&2
        exit 1
    fi
    [[ $cut == true ]] || { echo "The update ended before it could be cut: $1" >&2; exit 1; }
}
# Some texts wait to be sent, and some arrived and are not read yet.
take() {
    local _
    docker start "$project-worker-1" > /dev/null
    for _ in {1..60}; do [[ $(sql 'SELECT count(*) FROM radio_command_text') != 0 ]] || break; sleep 1; done
    data send
    data receive --count 40
    docker start "$project-worker-1" > /dev/null
    rm -rf -- "$work/before"
    data take "$work/before"
}
# Everything belongs to one version, and no data is gone.
holds() { # VERSION updated|returned|restored
    local service
    for service in app worker connectors; do is "$(runs "$service")" "running $1"; done
    is "$(git -C "$checkout" status --porcelain)" ''
    is "$(docker ps --all --quiet --filter "label=com.docker.compose.project=$project" --filter label=com.docker.compose.oneoff=True)" ''
    rm -rf -- "$work/after"
    data take "$work/after"
    data compare "$work/before" "$work/after" --like "$2" > "$work/compared" || {
        cat "$work/compared" >&2; exit 1; }
    grep -v '^  expected' "$work/compared"
    data check
    # A restore ends every session.
    [[ $2 == restored ]] || data sessions
}
# The command that the installer printed for the way back.
go_back() {
    local command
    command=$(grep -oE '(BUNNY_UI_[A-Z_]+=[^ ]+ )*\./deploy/compose\.sh restore [^ ]+' "$work/output" | tail -n 1)
    [[ -n $command ]] || { echo 'No way back was named' >&2; exit 1; }
    (cd "$checkout" && bash -c "${command%.}") > "$work/output" 2>&1 < /dev/null
}

step 'Get the release that people have, and offer it from a registry on this computer'
docker run --detach --name "$name" --publish "$registry:5000" "$registry_image" > /dev/null
for _ in {1..30}; do if curl --silent --fail --output /dev/null "http://$registry/v2/"; then break; fi; sleep 1; done
for image in bunny-ui bunny-ui-publisher; do
    docker pull --quiet "$public/$image:$old" > /dev/null
    docker tag "$public/$image:$old" "$registry/$image:old"
    docker push --quiet "$registry/$image:old" > /dev/null
done
old_commit=$(label_of "$registry/bunny-ui:old" revision)
old_version=$(label_of "$registry/bunny-ui:old" version)
commit=$(git -C "$root" rev-parse HEAD)
git -C "$root" merge-base --is-ancestor "$old_commit" "$commit" || {
    echo "This checkout has no history back to $old_version. Get it with: git fetch --unshallow" >&2; exit 1; }
if (( $# )); then
    docker pull --quiet "$1" > /dev/null
    docker pull --quiet "$2" > /dev/null
    docker tag "$1" "$name-app:1"
    docker tag "$2" "$name-publisher:1"
    for image in app publisher; do is "$(label_of "$name-$image:1" revision)" "$commit"; done
    version=$(label_of "$name-app:1" version)
else
    version=v998.0.0
    docker build --quiet --label "$label.revision=$commit" --label "$label.version=$version" --tag "$name-app:1" --file "$here/Dockerfile" "$root"
    docker build --quiet --label "$label.revision=$commit" --label "$label.version=$version" --tag "$name-publisher:1" "$root/publisher"
fi
echo "From $old_version to $version"
releases init "$root" "$commit" "$registry" "$name-app:1" "$name-publisher:1"
origin=$work/releases/origin.git

step "Install $old_version with the commands of its time, and fill it"
git -C "$origin" update-ref refs/heads/main "$old_commit"
git clone --quiet --depth 1 "file://$origin" "$checkout"
releases latest old
BUNNY_UI_IMAGE=$registry/bunny-ui:latest BUNNY_UI_APP_PORT=$port ui up
data fill --count "${BUNNY_UI_TEST_MESSAGES:-1500}"
take

step 'Update to this version'
for image in app publisher; do
    target=bunny-ui
    [[ $image == app ]] || target+=-publisher
    docker tag "$name-$image:1" "$registry/$target:$version"
    docker push --quiet "$registry/$target:$version" > /dev/null
done
git -C "$origin" update-ref refs/heads/main "$commit"
releases latest "$version"
# The first installers had no such command, and their guide names both of these.
if ! grep -q '^  update ' <<< "$("$checkout/deploy/compose.sh" --help 2>/dev/null)"; then git -C "$checkout" pull --quiet; fi
ui update
says "BunnyUI now has version $version."
is "$(docker port "$project-app-1" | sed 's/.*://' | sort -u)" "$port"
holds "$version" updated
present=$version

if [[ $part != radios ]]; then
step 'A release whose migration destroys data, and whose app then does not start'
take
release v999.0.1 app-crashes
fails
says 'BunnyUI runs the version from before, with all its data'
holds "$present" returned

step 'A release that stops after its migration, with a part of the work done'
take
release v999.0.2 evidence-fails
fails
says 'BunnyUI runs the version from before, with all its data'
holds "$present" returned

step 'A return that is killed while the old data goes back, and the next start'
take
release v999.0.3 evidence-fails
cut_update is_returning
ui up
says 'BunnyUI runs the version from before, with all its data'
holds "$present" returned

step 'An update that is killed in its migration, and the next start'
take
SECONDS_OF_WORK=20 release v999.0.4 slow-good
cut_update is_changing
ui up
present=v999.0.4
holds "$present" updated
fi

if [[ $part != returns ]]; then
step 'A release whose radios do not start, and the way back'
take
release v999.0.5 connectors-crash
fails
says 'The new version has started, but a part of it does not work'
go_back
holds "$present" restored
data sign-in

step 'A release whose radios start, and stop again and again'
take
SECONDS_OF_WORK=10 release v999.0.6 plain-connectors-late
fails
says 'The new version has started, but a part of it does not work'
ui up && { echo 'This start must not succeed' >&2; exit 1; }

step 'The release after it repairs that'
release v999.0.7 good
ui update
says 'BunnyUI now has version v999.0.7.'
holds v999.0.7 updated
fi

step 'All updates kept the data'
