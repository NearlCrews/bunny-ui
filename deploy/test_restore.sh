#!/usr/bin/env bash
# Update, back up, and restore a real installation with fictional versions. This starts its own
# containers and a registry on this computer, and removes them, their images, and their data.
set -euo pipefail

here=$(cd -- "$(dirname -- "$0")" && pwd -P)
# Each part makes its own installation, so a part that failed can run again alone.
parts=(update interrupt return kill repair restore phones button)
commit_tested=$(git -C "$here" rev-parse --short HEAD)
[[ -z $(git -C "$here" status --porcelain) ]] || commit_tested+=' with changes'
chosen=("$@")
(( $# )) || chosen=("${parts[@]}")
for part in "${chosen[@]}"; do
    [[ " ${parts[*]} " == *" $part "* ]] || { echo "Choose from these parts: ${parts[*]}" >&2; exit 2; }
done

# Run several parts, and never more than two at the same time. The second one needs 6 GB of free
# memory, and the next ports.
run_parts() {
    local logs part slot pid status=0 failed='' waiting=("${chosen[@]}")
    local -A running=() names=()
    logs=$(mktemp -d)
    echo "The output of each part is in $logs"
    trap 'kill "${running[@]}" 2>/dev/null; wait' EXIT
    while (( ${#waiting[@]} + ${#running[@]} )); do
        for slot in 0 1; do
            (( ${#waiting[@]} )) && [[ -z ${running[$slot]:-} ]] || continue
            (( slot == 0 || ${#running[@]} == 0 )) ||
                (( $(sed -n 's/^MemAvailable: *\([0-9]*\) kB/\1/p' /proc/meminfo) >= 6 * 1024 * 1024 )) || continue
            part=${waiting[0]}
            waiting=("${waiting[@]:1}")
            BUNNY_UI_TEST_PORT=$((${BUNNY_UI_TEST_PORT:-4222} + 2 * slot)) \
                BUNNY_UI_TEST_PHONE_PORT=$((${BUNNY_UI_TEST_PHONE_PORT:-4223} + 2 * slot)) \
                BUNNY_UI_TEST_REGISTRY_PORT=$((${BUNNY_UI_TEST_REGISTRY_PORT:-4229} - slot)) \
                "$here/test_restore.sh" "$part" > "$logs/$part" 2>&1 &
            running[$slot]=$!
            names[$!]=$part
            # The memory of a part shows only after its start, and the next one looks at it.
            (( ${#running[@]} > 1 )) || sleep 60
        done
        wait -n -p pid "${running[@]}" && status=0 || status=$?
        for slot in "${!running[@]}"; do [[ ${running[$slot]} != "$pid" ]] || unset "running[$slot]"; done
        if (( status )); then
            failed+=" ${names[$pid]}"
            grep -v '^sha256:' "$logs/${names[$pid]}" | tail -n 60 >&2
        else
            tail -n 1 "$logs/${names[$pid]}"
        fi
    done
    trap - EXIT
    [[ -z $failed ]] || { printf '\nThese parts failed on %s:%s\n' "$commit_tested" "$failed" >&2; exit 1; }
    rm -r -- "$logs"
    printf '\nAll parts passed on %s: %s\n' "$commit_tested" "${chosen[*]}"
}
if (( ${#chosen[@]} > 1 )); then
    run_parts
    exit
fi
part=${chosen[0]}

port=${BUNNY_UI_TEST_PORT:-4222}
registry_port=${BUNNY_UI_TEST_REGISTRY_PORT:-4229}
phone_port=${BUNNY_UI_TEST_PHONE_PORT:-4223}
registry=127.0.0.1:$registry_port
registry_image=docker.io/library/registry@sha256:a3d8aaa63ed8681a604f1dea0aa03f100d5895b6a58ace528858a7b332415373
export DOCKER_CONFIG=${DOCKER_CONFIG:-$HOME/.docker}
work=$(mktemp -d)
name=bunny-ui-restore-test-$$
export HOME=$work/home BUNNY_UI_STATE_DIR=$work/state
export GIT_CONFIG_GLOBAL=/dev/null GIT_AUTHOR_NAME=Test GIT_AUTHOR_EMAIL=test@example.invalid
export GIT_COMMITTER_NAME=Test GIT_COMMITTER_EMAIL=test@example.invalid
unset BUNNY_UI_IMAGE BUNNY_UI_PUBLISHER_IMAGE BUNNY_UI_ENABLE_PUBLISHER BUNNY_UI_APP_PORT \
    BUNNY_UI_PUBLIC_ORIGIN BUNNY_UI_TRUSTED_PROXY_IPS BUNNY_UI_VIRTUAL_NODE_PORT BUNNY_UI_REPORT BUNNY_UI_FIXTURE_MODE
mkdir -m 700 "$HOME" "$BUNNY_UI_STATE_DIR"
state_hash=$(printf '%s' "$BUNNY_UI_STATE_DIR" | sha256sum)
project=bunny-ui-${state_hash:0:12}
listener=

remove_all() {
    local image
    docker ps --all --quiet --filter "label=com.docker.compose.project=$project" | xargs -r docker rm --force --volumes
    docker rm --force --volumes "$name"
    docker volume ls --quiet --filter "label=com.docker.compose.project=$project" | xargs -r docker volume rm
    docker network ls --quiet --filter "label=com.docker.compose.project=$project" | xargs -r docker network rm
    for image in $(docker image ls --format '{{.Repository}}:{{.Tag}}' | grep -e "^$registry/" -e "^$name-" -e ":$project\$"); do
        docker image rm --force "$image"
    done
    # An image that was downloaded by its digest has no tag.
    xargs -r -n 1 docker image rm --force < "$work/images"
    rm -rf -- "$work"
}
# shellcheck source=deploy/test_helpers.sh
source "$here/test_helpers.sh"
trap cleanup EXIT
set -E
trap 'echo "Line $LINENO failed" >&2' ERR

refused() { # MESSAGE COMMAND...
    local message=$1
    shift
    if ui "$@"; then echo "Not refused: $*" >&2; exit 1; fi
    says "$message"
}
days() { sql 'SELECT days FROM message_retention'; }
schema() { sql 'SELECT version_num FROM alembic_version'; }
web_name() { sql 'SELECT label FROM web_name'; }
running() { docker ps --filter "label=com.docker.compose.project=$project" --format '{{.Label "com.docker.compose.service"}}' | sort | xargs; }
installed() { sed -n "s/^$1=//p" "$BUNNY_UI_STATE_DIR/installed"; }
saved() { sed -n 's/^Saved //p' "$work/output"; }
digest() { docker buildx imagetools inspect "$registry/bunny-ui:$1" --format '{{.Manifest.Digest}}'; }
# Run the last command that the installer named for going back.
go_back() {
    local command
    command=$(sed -n 's/^.*version.* from before, run: //p' "$work/output" | tail -n 1)
    [[ -n $command ]] || { echo 'No way back was named' >&2; exit 1; }
    run_named "$command"
}
run_named() { (cd "$work/checkout" && bash -c "$1") > "$work/output" 2>&1; }
reported() { sed -n "s/^$1=//p" "$work/report" | tail -n 1; }
present() { git -C "$work/checkout" log -1 --format=%s; }
at_stage() { grep -Fxq "stage=$1" "$BUNNY_UI_STATE_DIR/update"; }
has_moved() { at_stage 1 && [[ $(present) == "$1" ]]; }
# Save all data, and compare it later. Leave out what a running version and a request write:
# times of last use, request counts, measurements, and the jobs that the worker does at each full hour.
save_data() {
    local table excluded=()
    for table in auth_session auth_rate maintenance_state maintenance_task rollup_bucket rule_runtime \
        storage_pressure storage_sample web_name_status; do
        excluded+=(--exclude-table-data="public.$table")
    done
    docker exec "$project-database-1" pg_dump -U bunnyui -d bunnyui --schema=public --data-only --inserts \
        "${excluded[@]}" 2>/dev/null | grep '^INSERT' | LC_ALL=C sort > "$work/$1"
}
is_migrating() {
    grep -q migrate <<< "$(docker ps --no-trunc --filter "label=com.docker.compose.project=$project" \
        --filter label=com.docker.compose.oneoff=True --format '{{.Command}}')"
}
update() { rm -f "$work/report"; DOCKER_HOST=${engine:-${DOCKER_HOST:-}} BUNNY_UI_REPORT=$work/report ui update < /dev/null; }
settled() { # VERSION COMMIT
    is "$(installed app)" "$registry/bunny-ui@$(digest "$1")"
    is "$(docker inspect --format '{{.Config.Image}}' "$project-worker-1")" "$(installed app)"
    is "$(running)" "$all"
    is "$(present)" "$2"
    is "$(git -C "$work/checkout" status --porcelain)" ''
    is "$(signed_in)" 200
    is "$(web_name)" ridge
    for file in update update.first update.dump restore-pending stopped; do [[ ! -e $BUNNY_UI_STATE_DIR/$file ]]; done
}
returned() { # VERSION CAUSE
    local commit
    commit=$(present)
    release "$1"
    if update; then echo "Version $1 was not refused" >&2; exit 1; fi
    says "$2"
    is "$(tail -n 1 "$work/output")" 'The update did not work. BunnyUI runs the version from before, with all its data.'
    is "$(reported reason)" "$(tail -n 1 "$work/output")"
    settled 1 "$commit"
    is "$(schema)" "$head"
    same_data
}
# Kill an update and everything else as soon as a condition holds, as a power failure does.
kill_when() { # CONDITION...
    "$work/checkout/deploy/compose.sh" update > "$work/output" 2>&1 < /dev/null &
    for _ in {1..3000}; do
        if "$@" 2>/dev/null; then break; fi
        kill -0 "$!" 2>/dev/null || break
        sleep 0.05
    done
    "$@" || { echo "The update ended before it could be cut off: $*" >&2; exit 1; }
    kill_update
    wait "$!" 2>/dev/null || true
    # Some may be stopping already.
    while [[ -n $(running) ]]; do
        docker ps --quiet --filter "label=com.docker.compose.project=$project" | xargs -r docker kill > /dev/null 2>&1 || true
    done
    # What the killed command had started can live a little longer, and keeps the lock until it ends.
    timeout 60 flock "$BUNNY_UI_STATE_DIR/install.lock" true
    for command in ps setup-token; do
        ui "$command"
        says 'An update was interrupted. To finish it, run:'
    done
}
same_data() {
    save_data now
    diff "$work/data" "$work/now" | cut -c 1-300 | head -n 20 >&2
    cmp "$work/data" "$work/now"
}
all='app connectors database publisher worker'
# A docker command that notes what runs during a backup, and that can fail to list containers.
mkdir "$work/bin"
cat > "$work/bin/docker" <<EOT
#!/usr/bin/env bash
holds() { [[ \$(cat "$work/hold" 2>/dev/null) == "\$1" ]]; }
pause() { touch "$work/now"; sleep 900; }
case " \$* " in
    *' pg_dump '*) $(command -v docker) ps --filter label=com.docker.compose.project=$project \
        --format '{{.Label "com.docker.compose.service"}}' > "$work/during-backup"
        [[ ! -e $work/slow ]] || { touch "$work/now"; sleep 5; } ;;
    *' ps --no-trunc '*) [[ ! -e $work/no-list ]] || exit 1 ;;
    *' stop -t 35 '*) [[ ! -e $work/slow-stop ]] || { touch "$work/now"; sleep 2; } ;;
    # A return that stops in the middle of the new data, after it, and while the services start.
    *' psql '*' --file=- '*) ! holds data || { { head -n 200; pause; } | $(command -v docker) "\$@"; exit; } ;;
    *' run '*' migrate migrate '*) ! holds migrate || ! grep -qx stage=2 "$BUNNY_UI_STATE_DIR/update" || pause ;;
    *' up '*' --no-deps app '*) ! holds start || [[ -e $BUNNY_UI_STATE_DIR/update ]] || pause ;;
esac
exec $(command -v docker) "\$@"
EOT
# A disk that has the free MiB that the file "full" names, and a move of files that fills it.
cat > "$work/bin/df" <<EOT
#!/usr/bin/env bash
[[ -e $work/full ]] || exec $(command -v df) "\$@"
printf 'Filesystem 1024-blocks Used Available Capacity Mounted on\n/dev/test 9999999 9 %s 99%% /\n' "\$((\$(< "$work/full") * 1024))"
EOT
cat > "$work/bin/git" <<EOT
#!/usr/bin/env bash
holds() { [[ "\$(cat "$work/hold" 2>/dev/null)" == "\$1" ]] && grep -qx stage=2 "\$BUNNY_UI_STATE_DIR/update"; }
# Before the files return, and after that.
case " \$* " in
    *' checkout-index '*' --prefix='*) ! holds stop || { touch "$work/now"; sleep 900; } ;;
    *' update-ref '*) ! holds files || { $(command -v git) "\$@"; touch "$work/now"; sleep 900; } ;;
esac
exec $(command -v git) "\$@"
EOT
# The first file that an update moves fills the disk, or a return stops right after it.
cat > "$work/bin/mv" <<EOT
#!/usr/bin/env bash
if [[ "\$*" == */bunny-ui.files/* ]]; then
    if [[ -e $work/fills ]]; then
        cp "$work/checkout/.git/bunny-ui.files/only-6" "$work/checkout/only-6"
        $(command -v mv) "$work/fills" "$work/full"
        exit 1
    elif [[ "\$(cat "$work/hold" 2>/dev/null)" == half ]] && grep -qx stage=2 "\$BUNNY_UI_STATE_DIR/update"; then
        $(command -v mv) "\$@"
        touch "$work/now"
        sleep 900
    fi
fi
exec $(command -v mv) "\$@"
EOT
# A wait that a start did not need would show here.
cat > "$work/bin/sleep" <<EOT
#!/usr/bin/env bash
echo "\$1" >> "$work/waits"
exec $(command -v sleep) "\$@"
EOT
chmod +x "$work/bin/"*

# Kill a command and all that it started, but not what it started in the database container.
cut_off() { # STEP COMMAND...
    rm -f "$work/now"
    echo "$1" > "$work/hold"
    PATH=$work/bin:$PATH setsid "$work/checkout/deploy/compose.sh" "${@:2}" > "$work/output" 2>&1 < /dev/null &
    for _ in {1..3000}; do if [[ -e $work/now ]]; then break; fi; sleep 0.1; done
    [[ -e $work/now ]]
    sleep 1
    kill_update
    pkill -KILL --session "$!" || true
    wait "$!" 2>/dev/null || true
    rm "$work/hold"
}
# No command may wait without an end.
limited() { # COMMAND...
    local status=0
    rm -f "$work/report"
    BUNNY_UI_REPORT=$work/report PATH=$work/bin:$PATH timeout 300 "$work/checkout/deploy/compose.sh" "$@" > "$work/output" 2>&1 || status=$?
    [[ $status != 124 ]] || { echo "No end: $*" >&2; exit 1; }
    return "$status"
}

step 'Make a repository whose main branch is ahead of each release'
git init --quiet --bare --initial-branch main "$work/origin"
git -C "$work/origin" config uploadpack.allowAnySHA1InWant true
git clone --quiet "$work/origin" "$work/source" 2>/dev/null
mkdir "$work/source/publisher"
cp -R -- "$here" "$work/source/deploy"
# The label makes it an image of its own, so that removing it leaves the other one.
printf 'FROM %s\nLABEL test=one\n' "$name-app:1" > "$work/source/deploy/Dockerfile"
printf 'FROM %s\n' "$name-publisher:1" > "$work/source/publisher/Dockerfile"
# Each commit changes the installer, a Compose file, and a file that only it has.
for commit in {1..13}; do
    echo "# Commit $commit" | tee -a "$work/source/deploy/compose.sh" >> "$work/source/deploy/compose.yaml"
    echo "$commit" > "$work/source/only-$commit"
    # One release brings another database image, and it is the one of version 0.1.6.
    [[ $commit != 7 ]] || sed -i 's/postgres@sha256:[0-9a-f]*/postgres@sha256:d455254c50c665d80688ad9e17f061fcb1ce9c317a213ef8a3816022f10efd81/' \
        "$work/source/deploy/compose.yaml"
    git -C "$work/source" add --all
    git -C "$work/source" commit --quiet --message "$commit"
done
git -C "$work/source" push --quiet origin main 2>/dev/null
commit_of() { git -C "$work/source" log --format=%H --grep "^$1\$"; }

step 'Make fictional releases'
docker build --quiet --file "$here/Dockerfile" --tag "$name-app:1" "$here/.."
docker build --quiet --tag "$name-publisher:1" "$here/../publisher"
docker run --detach --name "$name" --publish "127.0.0.1:$registry_port:5000" "$registry_image" > /dev/null
head=$(docker run --rm --entrypoint python "$name-app:1" -c \
    'from bunnyui.storage.database import SCHEMA_REVISION; print(SCHEMA_REVISION)')
# Each one is the checkout with one change, and with one more migration if it names SQL.
make_version() { # VERSION SQL [SED_SCRIPT FILE [VERSION BEFORE]]
    local change='true' python=backend/src/bunnyui down=$head
    [[ -z ${5:-} ]] || down=29990101_$5
    if [[ -n $2 ]]; then
        change="sed -i 's/^SCHEMA_REVISION = .*/SCHEMA_REVISION = \"29990101_$1\"/' $python/storage/database.py \
 && printf '%s\n' 'from alembic import op' 'revision = \"29990101_$1\"' 'down_revision = \"$down\"' \
 'def upgrade():' '    op.execute(\"$2\")' > backend/migrations/versions/29990101_$1.py"
    fi
    [[ -z ${3:-} ]] || change+=" && sed -i '$3' $python/$4"
    printf 'FROM %s\nUSER 0\nRUN %s\nUSER 10001:10001\n' "$name-app:${5:-1}" "$change" |
        docker build --quiet --tag "$name-app:$1" -
}
stops_role() { printf 's/^        if role == "migrate":/        if role == "%s": raise SystemExit(7)\\n&/' "$1"; }
make_version 2 'ALTER TABLE message_retention ADD two integer'
make_version 3 'SELECT 1 / 0'
make_version 4 '' "$(stops_role restored)" runtime/cli.py
make_version 5 'UPDATE message_retention SET days = 71' "$(stops_role app)" runtime/cli.py
make_version 6 'UPDATE message_retention SET days = 72' "$(stops_role worker)" runtime/cli.py
make_version 7 '' 's/^EVIDENCE_VERSION = .*/EVIDENCE_VERSION = 99/' storage/evidence_tables.py
make_version 8 "SELECT pg_sleep(15)"
for _ in {1..30}; do
    if curl --silent --fail --output /dev/null "http://$registry/v2/"; then break; fi
    sleep 1
done
publish() { # TAG VERSION PUBLISHER_COMMIT
    local label=org.opencontainers.image
    echo "FROM $name-app:$2" | docker build --quiet --label "$label.version=v0.9.$2" \
        --label "$label.revision=$(commit_of "$2")" --tag "$registry/bunny-ui:$1" -
    echo "FROM $name-publisher:1" | docker build --quiet --label "$label.version=v0.9.$2" \
        --label "$label.revision=$(commit_of "$3")" --tag "$registry/bunny-ui-publisher:$1" -
    docker push --quiet "$registry/bunny-ui:$1"
    docker push --quiet "$registry/bunny-ui-publisher:$1"
    for image in "$registry/bunny-ui" "$registry/bunny-ui-publisher"; do
        docker buildx imagetools inspect "$image:$1" --format "$image@{{.Manifest.Digest}}" >> "$work/images"
    done
}
for version in 1 2 3 4 5 6 7 8; do publish "$version" "$version" "$version"; done > /dev/null
publish mixed 7 6 > /dev/null
release() { # VERSION
    docker buildx imagetools create --prefer-index=false --tag "$registry/bunny-ui:latest" "$registry/bunny-ui:$1"
    docker buildx imagetools create --prefer-index=false --tag "$registry/bunny-ui-publisher:latest" "$registry/bunny-ui-publisher:$1"
} > /dev/null 2>&1

step 'The first start takes the chosen version and remembers it'
# A clone without history, at the commit of the first release.
git -C "$work/origin" branch first "$(commit_of 1)"
git clone --quiet --depth 1 --branch first "file://$work/origin" "$work/checkout" 2>/dev/null
git -C "$work/checkout" branch --quiet --move main
release 1
export BUNNY_UI_OBSERVATION_FINGERPRINT_KEY_ID=observation-test
# The test looks for no radios on this computer. The installer remembers that.
BUNNY_UI_IMAGE=$registry/bunny-ui:1 BUNNY_UI_APP_PORT=$port ui up --no-usb
unset BUNNY_UI_OBSERVATION_FINGERPRINT_KEY_ID
is "$(installed app)" "$registry/bunny-ui@$(digest 1)"
is "$(running)" "$all"
curl --silent --fail --output /dev/null --cookie-jar "$work/cookies" \
    --header "Origin: http://127.0.0.1:$port" --header 'Content-Type: application/json' \
    --data "{\"setup_token\": \"$(<"$BUNNY_UI_STATE_DIR/secrets/setup_token")\", \"username\": \"test-owner\", \"password\": \"fictional password\"}" \
    "http://127.0.0.1:$port/api/v1/setup"
signed_in() {
    curl --silent --output /dev/null --write-out '%{http_code}' --cookie "$work/cookies" "http://127.0.0.1:$port/api/v1/auth/me"
}
sign_in() {
    curl --silent --fail --output /dev/null --cookie-jar "$work/cookies" \
        --header "Origin: http://127.0.0.1:$port" --header 'Content-Type: application/json' \
        --data '{"username": "test-owner", "password": "fictional password"}' "http://127.0.0.1:$port/api/v1/auth/login"
}
is "$(signed_in)" 200

# Every part begins with the first release, a backup of it, and a signed-in owner.
sql 'UPDATE message_retention SET days = 41; UPDATE runtime_state SET transmissions_paused = false'
# The name of the page in Tailscale stays through everything. Without a request for a sign-in, the
# publisher contacts nobody.
sql "INSERT INTO web_name (id, revision, label) VALUES (1, 1, 'ridge')"
epoch=$(sql 'SELECT epoch FROM runtime_state')
ui backup
first=$(saved)
save_data data

part_update() {
    step 'Restore only the data'
    is "$(stat -c %a "$first")" 700
    cmp "$first/version" "$BUNNY_UI_STATE_DIR/installed"
    # A backup names its version too if the image of that version has to be downloaded first.
    cp "$BUNNY_UI_STATE_DIR/installed" "$work/installed"
    missing=$registry/bunny-ui@$(digest 8)
    sed -i "s|^app=.*|app=$missing|" "$BUNNY_UI_STATE_DIR/installed"
    docker image rm --force "$registry/bunny-ui:8" "$missing" > /dev/null 2>&1 || true
    if docker image inspect "$missing" > /dev/null 2>&1; then echo 'The image is still here' >&2; exit 1; fi
    ui backup
    is "$(sed -n 's/^app=//p' "$(saved)/version")" "$missing"
    cp "$work/installed" "$BUNNY_UI_STATE_DIR/installed"
    sql 'UPDATE message_retention SET days = 55'
    # An older installer did not record the version, and its containers still name it.
    rm "$BUNNY_UI_STATE_DIR/installed"
    ui restore "$first/database.dump"
    says 'Sign in again'
    is "$(installed app)" "$registry/bunny-ui@$(digest 1)"
    is "$(days)" 41
    is "$(web_name)" ridge
    is "$(sql 'SELECT transmissions_paused FROM runtime_state')" t
    [[ $(sql 'SELECT epoch FROM runtime_state') != "$epoch" ]]
    is "$(signed_in)" 401
    # The dump has no rights, so the migration has to give them again.
    is "$(sql 'SET ROLE bunnyui_app; SELECT count(*) FROM auth_owner')" 1
    is "$(sql "SELECT count(*) FROM pg_proc WHERE pronamespace = 'public'::regnamespace AND has_function_privilege('bunnyui_app', oid, 'EXECUTE')")" 0
    if sql 'SET ROLE bunnyui_worker; SELECT * FROM auth_owner' 2>/dev/null; then exit 1; fi
    is "$(running)" "$all"
    # The data from before the restore is safe too, and nothing arrives after it was saved.
    second=$(saved)
    HOME=$work/missing refused 'The backup of the present data failed' restore "$second"
    is "$(running)" "$all"
    is "$(days)" 41
    [[ ! -e $BUNNY_UI_STATE_DIR/restore-pending ]]
    PATH=$work/bin:$PATH ui restore "$second"
    is "$(cat "$work/during-backup")" database
    is "$(days)" 55
    ui restore "$first"
    is "$(days)" 41

    step 'An update changes the version, the files, and the schema, and keeps all data'
    release 2
    ui up
    says 'The version has not changed'
    is "$(installed app)" "$registry/bunny-ui@$(digest 1)"
    sign_in
    # Older installers left neither of these files.
    rm "$BUNNY_UI_STATE_DIR/settings" "$BUNNY_UI_STATE_DIR/installed"
    update
    settled 2 2
    is "$(cat "$BUNNY_UI_STATE_DIR/settings")" "BUNNY_UI_APP_PORT=$port"$'\n'BUNNY_UI_OBSERVATION_FINGERPRINT_KEY_ID=observation-test
    is "$(tail -n 1 "$work/output")" 'BunnyUI now has version v0.9.2.'
    is "$(schema)" 29990101_2
    is "$(days)" 41
    before=$(saved)
    is "$(reported back)" "BUNNY_UI_STATE_DIR=$BUNNY_UI_STATE_DIR ./deploy/compose.sh restore $before"
    update
    says 'already has the newest version, v0.9.2'
    release 1
    update
    says 'stays on version v0.9.2, because v0.9.1 is older'
    settled 2 2

    step 'An older version does not touch newer data'
    BUNNY_UI_IMAGE=$registry/bunny-ui:1 refused 'newer version of BunnyUI than the one that you chose' up
    is "$(running)" "$all"

    step 'Return to the version and the data from before the update'
    # The old images are still here, so this needs no network.
    docker stop "$name" > /dev/null
    ui restore "$before"
    docker start "$name" > /dev/null
    is "$(installed app)" "$registry/bunny-ui@$(digest 1)"
    is "$(schema)" "$head"
    is "$(days)" 41
    ui up
    is "$(installed app)" "$registry/bunny-ui@$(digest 1)"
    sign_in
    save_data data

    step 'Nothing changes when a check fails'
    unchanged() { # MESSAGE
        local started
        started=$(docker inspect --format '{{.State.StartedAt}}' "$project-app-1")
        if update; then echo "Not refused: $1" >&2; exit 1; fi
        says "$1"
        is "$(reported reason | grep -cF -- "$1")" 1
        is "$(docker inspect --format '{{.State.StartedAt}}' "$project-app-1")" "$started"
        [[ ! -e $BUNNY_UI_STATE_DIR/update ]]
    }
    release 3
    echo mine > "$work/checkout/only-3"
    unchanged 'A file that you changed or added is in the way'
    rm "$work/checkout/only-3"
    echo mine >> "$work/checkout/deploy/compose.yaml"
    unchanged 'A file that you changed or added is in the way'
    git -C "$work/checkout" checkout --quiet -- .
    git -C "$work/checkout" switch --quiet --create other
    unchanged 'This folder does not follow new versions'
    git -C "$work/checkout" switch --quiet main
    git -C "$work/checkout" commit --quiet --allow-empty --message own
    unchanged 'This folder has commits of its own'
    git -C "$work/checkout" reset --quiet --hard HEAD~1
    git -C "$work/checkout" remote set-url origin "file://$work/missing"
    unchanged 'Git could not get the new files'
    git -C "$work/checkout" remote set-url origin "file://$work/origin"
    BUNNY_UI_IMAGE=$registry/bunny-ui:mixed unchanged 'do not belong together'
    BUNNY_UI_IMAGE=$registry/bunny-ui:missing unchanged 'Docker could not get'
    engine=unix:///nonexistent unchanged 'Docker does not answer'
    touch "$work/no-list"
    PATH=$work/bin:$PATH unchanged 'BunnyUI could not be stopped. Nothing has changed, and BunnyUI runs as before.'
    # What was off before the update is off after it, and the message says so.
    docker ps --quiet --filter "label=com.docker.compose.project=$project" | xargs docker stop > /dev/null
    if PATH=$work/bin:$PATH update; then exit 1; fi
    says 'BunnyUI could not be stopped. Nothing has changed. BunnyUI is off, as before. To start it, run: '
    rm "$work/no-list"
    run_named "$(sed -n 's/^.*To start it, run: //p' "$work/output")"
    settled 1 2
}

part_interrupt() {
    step 'An interruption while BunnyUI is stopped starts it again, or says how'
    # Run a command in a terminal of its own, and interrupt it when the file "now" exists.
    interrupt() { # key|window|TERM|KILL COMMAND...
        rm -f "$work/now"
        PATH=$work/bin:$PATH python3 - "$work/now" "$1" "$work/checkout/deploy/compose.sh" "${@:2}" > "$work/output" <<'EOT'
import os, pty, select, signal, sys, time

now, how, *command = sys.argv[1:]
pid, terminal = pty.fork()
if pid == 0:
    # A test that runs in the background would pass on that it ignores Ctrl+C.
    for number in (signal.SIGINT, signal.SIGQUIT, signal.SIGHUP, signal.SIGTERM):
        signal.signal(number, signal.SIG_DFL)
    os.execv(command[0], command)
end = time.monotonic() + 300
sent = False
while time.monotonic() < end:
    if not sent and os.path.exists(now):
        sent = True
        if how == "key":
            os.write(terminal, b"\x03")
        elif how == "window":
            os.close(terminal)
            break
        elif how == "KILL":
            os.killpg(pid, signal.SIGKILL)
        else:
            os.kill(pid, signal.SIGTERM)
    if select.select([terminal], [], [], 0.1)[0]:
        try:
            sys.stdout.buffer.write(os.read(terminal, 65536))
        except OSError:
            break
sys.stdout.flush()
if not sent or os.waitpid(pid, 0)[1] == 0:
    sys.exit("The command was not interrupted")
EOT
    }
    # From here on, the containers name their image by its digest.
    ui up
    # While the services stop, the errors of Docker are hidden, but not this message.
    touch "$work/slow-stop"
    interrupt key restore "$first"
    rm "$work/slow-stop"
    says 'Nothing has changed, and BunnyUI runs as before'
    for _ in {1..60}; do if [[ $(signed_in) == 200 ]]; then break; fi; sleep 1; done
    settled 1 1
    touch "$work/slow"
    for how in key window TERM; do
        for command in restore up; do
            if [[ $command == restore ]]; then
                interrupt "$how" restore "$first"
            else
                BUNNY_UI_IMAGE=$registry/bunny-ui:2 interrupt "$how" up
            fi
            is "$(cat "$work/during-backup")" database
            [[ $how == window ]] || says 'Nothing has changed, and BunnyUI runs as before'
            # The containers run again, and the app needs a moment.
            for _ in {1..60}; do if [[ $(signed_in) == 200 ]]; then break; fi; sleep 1; done
            settled 1 1
            is "$(schema)" "$head"
            is "$(find "$HOME" -name '*.partial')" ''
        done
    done
    for command in restore up; do
        if [[ $command == restore ]]; then
            interrupt KILL restore "$first"
        else
            BUNNY_UI_IMAGE=$registry/bunny-ui:2 interrupt KILL up
        fi
        is "$(running)" database
        for next in ps backup; do
            ui "$next"
            says 'BunnyUI was stopped for a change that did not finish. To start it, run:'
        done
        ui up
        settled 1 1
        ui ps
        if grep -q 'did not finish' "$work/output"; then exit 1; fi
    done
    rm "$work/slow"
    # A migration that was cut off never ends later, when the old version runs again.
    for how in key KILL; do
        (for _ in {1..3000}; do if is_migrating; then break; fi; sleep 0.1; done; touch "$work/now") &
        BUNNY_UI_IMAGE=$registry/bunny-ui:8 interrupt "$how" up
        wait "$!"
        [[ $how == KILL ]] || says 'This command was interrupted, and BunnyUI is stopped. To start it, run:'
        ui up
        settled 1 1
        # Its query takes 15 seconds, and nothing of it may be left.
        for _ in {1..20}; do
            left=$(sql "SELECT count(*) FROM pg_stat_activity WHERE state = 'active' AND query LIKE '%pg_sleep%' AND pid <> pg_backend_pid()")
            [[ $left != 0 ]] || break
            sleep 1
        done
        is "$left" 0
        sleep 1
        is "$(schema)" "$head"
    done
    same_data
}

part_return() {
    step 'A failed change of the database returns to the version from before'
    returned 3 'The change of the database failed'

    step 'An app that does not start returns to the version, the files, and the data from before'
    returned 5 'BunnyUI did not start'

    step 'A file of your own stays, also through a return'
    echo mine > "$work/checkout/notes"
    echo mine > "$work/checkout/only-1"
    commit=$(present)
    if update; then exit 1; fi
    is "$(present)" "$commit"
    is "$(cat "$work/checkout/notes" "$work/checkout/only-1")" $'mine\nmine'
    git -C "$work/checkout" checkout --quiet -- .
    rm "$work/checkout/notes"
    settled 1 "$commit"

    step 'With a full disk, the one command that is named is enough after there is room'
    release 6
    # Enough for the images, and not for the copies of the data, and then nothing at all.
    for free in 520 0; do
        echo "$free" > "$work/full"
        PATH=$work/bin:$PATH refused "of free space for a safe update, and has $free MiB. Nothing has changed." update
        settled 1 "$commit"
    done
    mv "$work/full" "$work/fills"
    if PATH=$work/bin:$PATH update; then exit 1; fi
    says 'has 0 MiB of free space, and BunnyUI needs at least 512 MiB. Make room first. '
    is "$(reported reason | grep -c '^The disk is full: .* Make room first. The update did not work, ')" 1
    back=$(reported back)
    is "$back" "BUNNY_UI_STATE_DIR=$BUNNY_UI_STATE_DIR ./deploy/compose.sh up"
    for command in up update "restore $first"; do
        # shellcheck disable=SC2086 # A command and its argument.
        PATH=$work/bin:$PATH refused 'The disk is full: ' $command
    done
    says "nothing was started. Then run: BUNNY_UI_STATE_DIR=$BUNNY_UI_STATE_DIR ./deploy/compose.sh restore $first"
    is "$(present)" "$commit"
    is "$(cat "$work/checkout/only-6")" 6
    rm "$work/full"
    run_named "$back"
    sign_in
    settled 1 "$commit"
    is "$(days)" 41
    save_data data

    step 'A return that is cut off goes on, and keeps sessions, API keys, and waiting texts'
    key=$(curl --silent --fail --cookie "$work/cookies" --header "Origin: http://127.0.0.1:$port" \
        --header 'Content-Type: application/json' --header 'Idempotency-Key: 00000000-0000-4000-8000-000000000001' \
        --data '{"name": "Test", "scopes": ["observe:read"]}' "http://127.0.0.1:$port/api/v1/auth/credentials" |
        sed -n 's/^.*"token": *"\([^"]*\)".*$/\1/p')
    [[ -n $key ]]
    # This text waits for a radio that does not exist.
    docker exec --interactive "$project-app-1" python - <<'EOT'
from bunnyui.domain.command_routing import (
    BROADCAST_ID,
    MAX_QUEUE_TIME,
    ChannelMessage,
    CommandRadio,
    CommandRequest,
    CommandTarget,
    Operation,
)
from bunnyui.domain.commands import accept, queue
from bunnyui.domain.observations import Protocol, utc_now
from bunnyui.runtime.config import Config
from bunnyui.storage.command_codec import new_command_row
from bunnyui.storage.command_tables import CommandTextRow
from bunnyui.storage.database import Database
from bunnyui.storage.models import RuntimeState

now = utc_now()
mesh = Protocol.MESHTASTIC
radio = CommandRadio("gone", "net", mesh, "!0a0b0c0d", 1, 3)
target = CommandTarget("net", mesh, BROADCAST_ID, False, True)
request = CommandRequest(
    "waiting", Operation.CHANNEL_TEXT, radio, target, now, now + MAX_QUEUE_TIME, message=ChannelMessage(None)
)
command = queue(accept(request), earliest_send_at=now, at=now)
with Database(Config.from_env(role="app").database_url).session() as session:
    epoch = session.get(RuntimeState, 1).epoch
    session.add(new_command_row(command, actor="test", epoch=epoch, request_key="waiting", fingerprint="0" * 64))
    session.flush()
    session.add(CommandTextRow(command_id="waiting", body="fictional text"))
EOT
    kept() {
        says 'The update did not work. BunnyUI runs the version from before, with all its data.'
        is "$(reported returned)" true
        settled 1 "$commit"
        is "$(schema)" "$head"
        is "$(days)" 41
        is "$(sql "SELECT body FROM radio_command_text WHERE command_id = 'waiting'")" 'fictional text'
        is "$(curl --silent --output /dev/null --write-out '%{http_code}' --header "Authorization: Bearer $key" \
            "http://127.0.0.1:$port/api/v1/networks")" 200
    }
    # Killed before the return begins. The next command finds out that the new version does not work.
    release 5
    kill_when at_stage 1
    limited up
    kept
    kill_when at_stage 1
    if limited update; then exit 1; fi
    is "$(reported reason)" "$(tail -n 1 "$work/output")"
    kept
    for at in stop half files data migrate start; do
        # One that fails after it changed the data, and one that fails at once.
        case $at in data | migrate) release 5 ;; *) release 3 ;; esac
        cut_off "$at" update
        [[ $at == start ]] || at_stage 2
        # The containers stop too, as after a power failure.
        if [[ $at == half || $at == files || $at == start ]]; then
            docker ps --quiet --filter "label=com.docker.compose.project=$project" | xargs -r docker kill > /dev/null
        fi
        if [[ $at == files ]]; then
            if limited update; then exit 1; fi
            is "$(reported reason)" "$(tail -n 1 "$work/output")"
        else
            limited up
        fi
        kept
    done
    # An update first ends the return, and then tries the new version again.
    cut_off start update
    if limited update; then exit 1; fi
    is "$(grep -Fc 'BunnyUI is ready at ' "$work/output")" 1
    kept
    # Without the full copy, only the restore is left, and it ends all of these.
    cut_off data update
    rm "$BUNNY_UI_STATE_DIR/update.dump"
    if limited up; then exit 1; fi
    says "Run: BUNNY_UI_STATE_DIR=$BUNNY_UI_STATE_DIR ./deploy/compose.sh restore "
    run_named "$(reported back)"
    sign_in
    settled 1 "$(present)"
    is "$(sql 'SELECT count(*) FROM radio_command_text')" 0
    save_data data

    step 'After the radios started, nothing returns by itself'
    release 6
    if update; then exit 1; fi
    says 'The new version has started, but a part of it does not work'
    is "$(days)" 72
    is "$(sed -n 's/^stage=//p' "$BUNNY_UI_STATE_DIR/update")" 3
    back=$(reported back)
    run_named "$back"
    is "$(days)" 41
    is "$(running)" "$all"
    [[ ! -e $BUNNY_UI_STATE_DIR/update ]]
    sign_in
    settled 1 6
    save_data data

    step 'New evidence without a new schema is a change too'
    release 7
    # The network can end as soon as something has stopped.
    soon() {
        for _ in {1..6000}; do if at_stage 0 2>/dev/null; then break; fi; sleep 0.05; done
        at_stage 0 || { echo 'The update never began' >&2; exit 1; }
        "$@"
    }
    soon docker stop "$name" > /dev/null &
    stopping=$!
    # A start that waits for the update continues with the new version and the new settings.
    mv "$BUNNY_UI_STATE_DIR/settings" "$work/settings"
    soon "$work/checkout/deploy/compose.sh" up > "$work/waiting" 2>&1 &
    waiter=$!
    update
    wait "$stopping"
    wait "$waiter" || { cat "$work/waiting" >&2; exit 1; }
    grep -Fq 'The version has not changed' "$work/waiting"
    cmp "$work/settings" "$BUNNY_UI_STATE_DIR/settings"
    docker start "$name" > /dev/null
    settled 7 7
    is "$(docker inspect --format '{{.Config.Image}}' "$project-database-1" | cut -d : -f 2 | cut -c 1-8)" d455254c
    is "$(sql 'SELECT version, ready FROM evidence_state')" '99|t'
    ui restore "$(saved)"
    is "$(sql 'SELECT version, ready FROM evidence_state')" '2|t'
    sign_in
    settled 1 7
    save_data data
}

part_kill() {
    step 'An update that is killed is finished by the next start'
    # An update from above has already fetched the history, if it needed it.
    if [[ $(git -C "$work/checkout" rev-parse --is-shallow-repository) == true ]]; then
        git -C "$work/checkout" fetch --quiet --unshallow
    fi
    killed_when() { # CONDITION...
        git -C "$work/checkout" reset --quiet --hard "$(commit_of 1)"
        release 8
        kill_when "$@"
    }
    again_from_old() {
        settled 8 8
        is "$(days)" 41
        ui restore "$(<"$BUNNY_UI_STATE_DIR/last-backup")"
        sign_in
        is "$(installed app)" "$registry/bunny-ui@$(digest 1)"
    }
    killed_when at_stage 0
    ui up
    settled 1 1
    same_data
    killed_when at_stage 0
    ui update
    settled 8 8
    ui restore "$(<"$BUNNY_UI_STATE_DIR/last-backup")"
    sign_in
    killed_when at_stage 1
    backups=$(find "$HOME" -name database.dump | wc -l)
    ui up
    is "$(find "$HOME" -name database.dump | wc -l)" "$backups"
    again_from_old
    killed_when is_migrating
    ui update
    again_from_old
    killed_when at_stage 3
    ui up
    again_from_old
    # After that stage, BunnyUI can have received data, so another change needs a new backup.
    killed_when at_stage 3
    older=$(<"$BUNNY_UI_STATE_DIR/last-backup")
    docker start "$project-database-1" > /dev/null
    for _ in {1..60}; do if sql 'UPDATE evidence_state SET ready = false' 2>/dev/null; then break; fi; sleep 1; done
    is "$(sql 'SELECT ready FROM evidence_state')" f
    ui up
    says 'BunnyUI makes a backup first'
    [[ -s $(saved)/database.dump && $(saved) != "$older" ]]
    # That backup leads to a version that was not complete, so the way back stays the same.
    is "$(<"$BUNNY_UI_STATE_DIR/last-backup")" "$older"
    again_from_old

    step 'Files that are only partly new never start'
    partly_new() { # CONTENT
        killed_when at_stage 1
        git -C "$work/checkout" reset --quiet --hard "$(commit_of 1)"
        git -C "$work/source" show "$(commit_of 8):deploy/compose.yaml" > "$work/checkout/deploy/compose.yaml"
        echo "$1" > "$work/checkout/only-8"
        echo mine > "$work/checkout/notes"
    }
    # Each file is as in one of the two releases, so the next start puts them right. An index that
    # Git cannot read comes back too, and so does a file that lost its text in a power failure.
    partly_new 8
    : > "$work/checkout/.git/index"
    head --bytes 8000 /dev/zero > "$work/checkout/deploy/compose.yaml"
    ui up
    is "$(cat "$work/checkout/notes")" mine
    rm "$work/checkout/notes"
    again_from_old
    # A file that is not can be the work of a person.
    partly_new mine
    touch "$work/checkout/.git/index.lock"
    : > "$work/checkout/.git/index"
    refused 'To repair them, run: ' up
    is "$(running)" ''
    is "$(cat "$work/checkout/only-8")" mine
    run_named "$(sed -n 's/^.*To repair them, run: //p' "$work/output")"
    again_from_old
    is "$(git -C "$work/checkout" show 'stash@{0}^3:only-8')" mine
    git -C "$work/checkout" stash clear

    step 'A restore comes before an interrupted update, and replaces it'
    killed_when at_stage 1
    printf 'source=%s\n' "$first" > "$BUNNY_UI_STATE_DIR/restore-pending"
    for command in up update backup; do refused 'A restore did not finish' "$command"; done
    ui restore "$first"
    [[ ! -e $BUNNY_UI_STATE_DIR/update ]]
    sign_in
    is "$(installed app)" "$registry/bunny-ui@$(digest 1)"

    step 'Damaged notes of an update do not keep BunnyUI off'
    # Only the notes know which files are new, so the files have all moved here.
    killed_when has_moved 8
    sed -i '$d' "$BUNNY_UI_STATE_DIR/update"
    cp "$BUNNY_UI_STATE_DIR/update" "$work/cut-journal"
    for command in up update; do refused 'are damaged. To return to the version and the data of the last backup, run: ' "$command"; done
    run_named "$(sed -n 's/^.*of the last backup, run: //p' "$work/output" | tail -n 1)"
    cmp "$work/cut-journal" "$BUNNY_UI_STATE_DIR/update.damaged"
    rm "$BUNNY_UI_STATE_DIR/update.damaged"
    sign_in
    settled 1 "$(present)"
    is "$(schema)" "$head"
    is "$(days)" 41

    step 'A command that is killed while it replaces the data blocks no other one'
    # A killed command leaves its session in the database only sometimes, so always make one.
    leave_lock() { # NAME_OF_THE_SESSION
        docker exec --detach --env "PGAPPNAME=$1" "$project-database-1" sh -c \
            "(echo 'BEGIN; LOCK TABLE public.alembic_version;'; sleep 100000) | psql -U bunnyui -d bunnyui"
        for _ in {1..30}; do
            if [[ $(sql "SELECT count(*) FROM pg_locks WHERE relation = 'public.alembic_version'::regclass
                AND mode = 'AccessExclusiveLock'") != 0 ]]; then return; fi
            sleep 1
        done
        return 1
    }
    for next in up restore; do
        git -C "$work/checkout" reset --quiet --hard "$(commit_of 1)"
        release 3
        cut_off data update
        at_stage 2
        if [[ $next == up ]]; then
            leave_lock bunny-ui-installer
            limited up
        else
            # Only a restart of the database ends a session that does not have the name.
            leave_lock psql
            limited restore "$(<"$BUNNY_UI_STATE_DIR/last-backup")"
            says 'so BunnyUI restarts the database'
            sign_in
        fi
        settled 1 "$(present)"
        is "$(days)" 41
    done
    for next in up restore; do
        cut_off data restore "$first"
        leave_lock bunny-ui-installer
        if [[ $next == up ]]; then
            if limited up; then exit 1; fi
            says 'A restore did not finish'
        fi
        limited restore "$first"
        sign_in
        settled 1 "$(present)"
        is "$(days)" 41
    done
    # Without unfinished work, nothing of somebody else is ended, and the words name what to do.
    leave_lock psql
    for command in up "restore $first"; do
        # shellcheck disable=SC2086 # A command and its argument.
        if limited $command; then exit 1; fi
        says 'The database does not answer. Nothing has changed. Restart it, and then try again: docker restart '
    done
    is "$(running)" "$all"
    run_named "$(sed -n 's/^.*and then try again: //p' "$work/output")"
    for _ in {1..60}; do if sql 'SELECT 1' > /dev/null 2>&1; then break; fi; sleep 1; done
    limited up

    step 'The first contract between an old installer and this one'
    # This is what an old installer does. Never change it, because installed copies cannot change.
    contract() { # FORMAT
        docker stop "$project-app-1" "$project-worker-1" "$project-connectors-1" > /dev/null
        docker pull --quiet "$registry/bunny-ui:2" > /dev/null
        docker pull --quiet "$registry/bunny-ui-publisher:2" > /dev/null
        cat > "$BUNNY_UI_STATE_DIR/update" <<EOT
app=$registry/bunny-ui@$(digest 2)
backup=$1
commit=$(commit_of 2)
format=$2
from=$(commit_of 1)
publisher=$(docker buildx imagetools inspect "$registry/bunny-ui-publisher:2" --format "$registry/bunny-ui-publisher@{{.Manifest.Digest}}")
stage=1
EOT
        (
            exec 9>"$BUNNY_UI_STATE_DIR/install.lock"
            flock 9
            ui up
        )
    }
    ui backup
    newest=$(saved)
    git -C "$work/checkout" reset --quiet --hard "$(commit_of 2)"
    if contract "$newest" 2; then exit 1; fi
    says 'An installer of another version began an update'
    is "$(schema)" "$head"
    contract "$newest" 1
    is "$(schema)" 29990101_2
    [[ ! -e $BUNNY_UI_STATE_DIR/update ]]
    ui restore "$newest"
}

part_repair() {
    step 'A newer release repairs a version whose radios do not start'
    make_version 9 'ALTER TABLE message_retention ADD nine integer' "$(stops_role connectors)" runtime/cli.py
    make_version 10 'UPDATE message_retention SET days = 70' \
        's/if role == "connectors": raise/if role in ("app", "connectors"): raise/' runtime/cli.py 9
    make_version 11 'ALTER TABLE message_retention ADD eleven integer' '/raise SystemExit(7)/d' runtime/cli.py 9
    make_version 12 '' 's/^        if role == "migrate":/        if role == "connectors": __import__("time").sleep(10); raise SystemExit(7)\n&/' runtime/cli.py 11
    make_version 13 '' '/raise SystemExit(7)/d' runtime/cli.py 12
    for version in 9 10 11 12 13; do publish "$version" "$version" "$version"; done > /dev/null
    release 9
    if update; then exit 1; fi
    says 'The new version has started, but a part of it does not work'
    says 'The service connectors does not work'
    oldest=$(<"$BUNNY_UI_STATE_DIR/last-backup")
    way="BUNNY_UI_STATE_DIR=$BUNNY_UI_STATE_DIR ./deploy/compose.sh restore $oldest"
    is "$(reported back)" "$way"
    # The version is in use, and this came after its start.
    sql 'UPDATE message_retention SET days = 64'
    # Everything that the present, incomplete version needs is still there.
    still_open() {
        at_stage 3
        is "$(sed -n 's/^app=//p' "$BUNNY_UI_STATE_DIR/update")" "$registry/bunny-ui@$(digest 9)"
        is "$(installed app)" "$registry/bunny-ui@$(digest 1)"
        is "$(<"$BUNNY_UI_STATE_DIR/last-backup")" "$oldest"
        [[ ! -e $BUNNY_UI_STATE_DIR/update.first && ! -e $BUNNY_UI_STATE_DIR/update.dump ]]
        is "$(present)" 9
        is "$(schema)" 29990101_9
        is "$(days)" 64
    }
    if update; then exit 1; fi
    says 'No newer version with a repair exists yet.'
    is "$(reported back)" "$way"
    still_open
    docker stop "$name" > /dev/null
    if update; then exit 1; fi
    says 'BunnyUI cannot see whether a repaired version exists.'
    docker start "$name" > /dev/null
    still_open

    step 'A repair that does not work leaves everything as it was'
    release 10
    if update; then exit 1; fi
    says 'The update did not work. The version from before is back with all its data, but a part of it still does not work.'
    is "$(reported back)" "$way"
    still_open

    step 'A repair that is killed loses neither the data nor the way back'
    release 11
    kill_when at_stage 0
    [[ -e $BUNNY_UI_STATE_DIR/update.first ]]
    cp "$BUNNY_UI_STATE_DIR/update.first" "$work/first-journal"
    refused "$way" up
    still_open
    cmp "$work/first-journal" "$BUNNY_UI_STATE_DIR/update"
    # The moment before: the copy exists, and the new journal does not.
    cp "$work/first-journal" "$BUNNY_UI_STATE_DIR/update.first"
    refused "$way" up
    if grep -q 'just before this update' "$work/output"; then exit 1; fi
    still_open
    kill_when at_stage 1
    is "$(<"$BUNNY_UI_STATE_DIR/last-backup")" "$oldest"
    cmp "$work/first-journal" "$BUNNY_UI_STATE_DIR/update.first"
    ui up
    settled 11 11
    is "$(days)" 64
    is "$(schema)" 29990101_11
    # A start in which nothing is new does not wait.
    sleep 20
    rm -f "$work/waits"
    PATH=$work/bin:$PATH ui up
    is "$(sort -u "$work/waits")" 0
    ui restore "$oldest"
    is "$(days)" 41
    is "$(installed app)" "$registry/bunny-ui@$(digest 1)"

    step 'A return from a repair that is killed goes on to the version before the repair'
    git -C "$work/checkout" reset --quiet --hard "$(commit_of 1)"
    release 9
    if update; then exit 1; fi
    oldest=$(<"$BUNNY_UI_STATE_DIR/last-backup")
    sql 'UPDATE message_retention SET days = 64'
    release 10
    kill_when at_stage 2
    [[ -e $BUNNY_UI_STATE_DIR/update.first ]]
    # The version before this update is the one whose radios do not start.
    refused 'BunnyUI did not start' up
    says 'The return to the version from before was interrupted, and goes on now.'
    says 'The update did not work. The version from before is back, with all its data. BunnyUI did not start.'
    still_open

    step 'A repair that is killed and does not work returns to that version too'
    kill_when at_stage 1
    [[ -e $BUNNY_UI_STATE_DIR/update.first ]]
    refused 'BunnyUI did not start' up
    says 'The new version does not work here. BunnyUI returns to the version from before.'
    still_open
    sign_in
    release 11
    update
    settled 11 11
    is "$(days)" 64
    ui restore "$oldest"

    step 'Without an interruption, an update repairs the version at once'
    git -C "$work/checkout" reset --quiet --hard "$(commit_of 1)"
    sign_in
    release 9
    if update; then exit 1; fi
    sql 'UPDATE message_retention SET days = 64'
    release 11
    update
    settled 11 11
    is "$(days)" 64

    step 'A service that is healthy once and then stops again and again is a failure'
    release 12
    if update; then exit 1; fi
    says 'The new version has started, but a part of it does not work'
    says 'The service connectors does not work'
    at_stage 3
    for _ in 1 2 3; do
        refused 'BunnyUI did not start' up
        at_stage 3
    done
    is "$(installed app)" "$registry/bunny-ui@$(digest 11)"
    run_named "$(reported back)"
    is "$(installed app)" "$registry/bunny-ui@$(digest 11)"
    is "$(days)" 64

    step 'The third release repairs what the second one could not'
    ui restore "$oldest"
    git -C "$work/checkout" reset --quiet --hard "$(commit_of 1)"
    sign_in
    release 9
    if update; then exit 1; fi
    first_backup=$(<"$BUNNY_UI_STATE_DIR/last-backup")
    sql 'UPDATE message_retention SET days = 64'
    release 12
    if update; then exit 1; fi
    at_stage 3
    is "$(sed -n 's/^app=//p' "$BUNNY_UI_STATE_DIR/update")" "$registry/bunny-ui@$(digest 12)"
    # Both ways are named: to the last version that worked, and to the data before this update.
    is "$(reported back)" "BUNNY_UI_STATE_DIR=$BUNNY_UI_STATE_DIR ./deploy/compose.sh restore $first_backup"
    says "update when a newer release exists: BUNNY_UI_STATE_DIR=$BUNNY_UI_STATE_DIR ./deploy/compose.sh restore $(saved)"
    [[ $(saved) != "$first_backup" ]]
    release 13
    update
    settled 13 13
    is "$(days)" 64
    is "$(schema)" 29990101_11
}

part_restore() {
    step 'A start that another version fails names the way back'
    BUNNY_UI_IMAGE=$registry/bunny-ui:3 BUNNY_UI_REPORT=$work/report refused 'The change of the database failed, and BunnyUI is stopped' up
    is "$(schema)" "$head"
    is "$(running)" database
    go_back
    is "$(installed app)" "$registry/bunny-ui@$(digest 1)"
    is "$(running)" "$all"
    # Another program takes the port, as soon as the file is there.
    take_port() { # FILE
        python3 - "$1" "$port" "$work/taken" <<'EOT' &
import pathlib, socket, sys, time

while not pathlib.Path(sys.argv[1]).exists():
    time.sleep(0.1)
server = socket.create_server(("127.0.0.1", int(sys.argv[2])))
pathlib.Path(sys.argv[3]).touch()
time.sleep(900)
EOT
        listener=$!
    }
    free_port() {
        kill "$listener"
        wait "$listener" 2>/dev/null || true
        listener=
        rm "$work/taken"
    }
    docker stop "$project-app-1" > /dev/null
    take_port "$work"
    wait_for -e "$work/taken"
    BUNNY_UI_IMAGE=$registry/bunny-ui:2 refused "Port $port is taken. Run: BUNNY_UI_APP_PORT=" up
    is "$(schema)" "$head"
    free_port
    # Now it is taken only after the installer has looked, while the backup is made.
    rm -f "$work/now"
    touch "$work/slow"
    take_port "$work/now"
    PATH=$work/bin:$PATH BUNNY_UI_IMAGE=$registry/bunny-ui:2 refused 'BunnyUI did not start' up
    rm "$work/slow"
    is "$(schema)" 29990101_2
    is "$(installed app)" "$registry/bunny-ui@$(digest 1)"
    cp "$work/output" "$work/failed-start"
    free_port
    refused 'To continue with the newest version' up
    says 'To return to the version and the data from before'
    # Returning while the port is taken again restores the data, and settles the version.
    take_port "$work"
    wait_for -e "$work/taken"
    cp "$work/failed-start" "$work/output"
    if go_back; then exit 1; fi
    says 'The data is restored, but BunnyUI did not start'
    is "$(installed app)" "$registry/bunny-ui@$(digest 1)"
    is "$(schema)" "$head"
    free_port
    ui up
    is "$(running)" "$all"

    step 'A file that is not a complete backup stops nothing'
    size=$(stat -c %s "$first/database.dump")
    head -c $((size - 5)) "$first/database.dump" > "$work/cut.dump"
    echo 'not a backup' > "$work/text"
    for file in cut.dump text; do refused 'cannot be read as a backup' restore "$work/$file"; done
    is "$(running)" "$all"

    step 'A restore that fails in the middle changes nothing'
    # The setting is one that the script of a backup changes, so this index works only here.
    sql "CREATE FUNCTION public.broken(a integer) RETURNS integer LANGUAGE plpgsql IMMUTABLE AS \$\$ BEGIN
        IF current_setting('client_min_messages') = 'warning' THEN RAISE 'broken'; END IF; RETURN a; END \$\$;
        CREATE TABLE public.broken (a integer); INSERT INTO public.broken VALUES (1);
        CREATE INDEX broken_index ON public.broken (public.broken(a))"
    ui backup
    broken=$(saved)/database.dump
    sql 'DROP TABLE public.broken; DROP FUNCTION public.broken; UPDATE message_retention SET days = 62'
    refused 'A restore did not finish' restore "$broken"
    is "$(days)" 62
    is "$(running)" database
    for command in up update backup; do refused 'A restore did not finish' "$command"; done
    says "restore $broken"
    safety=$(sed -n 's/^backup=//p' "$BUNNY_UI_STATE_DIR/restore-pending")
    says "restore $safety"
    ui restore "$safety"
    is "$(days)" 62
    [[ ! -e $BUNNY_UI_STATE_DIR/restore-pending ]]

    step 'A failure after the new data is in place can be repeated'
    BUNNY_UI_IMAGE=$registry/bunny-ui:4 refused 'A restore did not finish' restore "$first/database.dump"
    is "$(days)" 41
    refused 'A restore did not finish' up
    safety=$(sed -n 's/^backup=//p' "$BUNNY_UI_STATE_DIR/restore-pending")
    ui restore "$first/database.dump"
    is "$(days)" 41
    is "$(installed app)" "$registry/bunny-ui@$(digest 1)"
    ui restore "$safety"
    is "$(days)" 62

    step 'A local build returns as an image, or from its commit'
    ui up --build
    build=$(installed app)
    [[ $build == sha256:* ]]
    is "$(installed commit)" "$(git -C "$work/checkout" rev-parse HEAD)"
    ui backup
    local_backup=$(saved)
    refused 'This version was built on this computer' update
    git -C "$work/checkout" config user.name Test
    echo 'LABEL test=three' >> "$work/checkout/deploy/Dockerfile"
    git -C "$work/checkout" commit --quiet --all --message build
    ui up --build
    newer=$(installed app)
    [[ $newer == sha256:* && $newer != "$build" ]]
    ui restore "$local_backup"
    is "$(installed app)" "$build"
    BUNNY_UI_IMAGE=$newer BUNNY_UI_PUBLISHER_IMAGE=$(installed publisher) ui up
    is "$(installed app)" "$newer"
    docker image rm --force "bunny-ui-app-kept:$project" "$build" > /dev/null
    refused 'Check out that commit' restore "$local_backup"
    git -C "$work/checkout" reset --quiet --hard "$(sed -n 's/^commit=//p' "$local_backup/version")"
    ui restore "$local_backup"
    is "$(running)" "$all"
    # A chosen release replaces a local build, with the same checks.
    BUNNY_UI_IMAGE=$registry/bunny-ui:8 ui update
    is "$(installed app)" "$registry/bunny-ui@$(digest 8)"

    step 'After a stop, the version stays, and lost data is not replaced by an empty database'
    ui down
    ui up
    is "$(days)" 62
    ui down --volumes
    refused 'The database of this installation is missing' up
}

part_phones() {
    step 'Phones get a port of their own, and lose it again'
    # The address of the Docker bridge belongs to this computer, and no other device can reach it.
    bridge=$(docker network inspect bridge --format '{{(index .IPAM.Config 0).Gateway}}')
    BUNNY_UI_VIRTUAL_NODE_PORT=$phone_port ui up --phones "$bridge"
    says "connect to $bridge, port $phone_port"
    is "$(docker port "$project-phones-1")" "$phone_port/tcp -> $bridge:$phone_port"
    is "$(docker port "$project-connectors-1")" ''
    # A stand-in for a phone connection answers in the connectors container.
    docker exec --detach "$project-connectors-1" python -c "
import socket
server = socket.create_server(('0.0.0.0', $phone_port))
while True:
    app, _ = server.accept()
    app.sendall(b'radio')
    app.close()"
    answer() {
        python3 -c "
import socket
with socket.create_connection(('$bridge', $phone_port), 5) as app:
    print(app.recv(5).decode())"
    }
    for _ in {1..20}; do if [[ $(answer) == radio ]]; then break; fi; sleep 0.5; done
    is "$(answer)" radio
    ui up
    is "$(running)" 'app connectors database phones publisher worker'
    refused 'This computer does not have the address 192.168.255.254' up --phones 192.168.255.254
    # A router can change the address. Then only the phones wait, and the setting stays.
    sed -i 's/^phones=.*/phones=192.168.255.254/' "$BUNNY_UI_STATE_DIR/settings"
    ui up
    says 'this computer does not have the address 192.168.255.254 now, so phones cannot connect'
    is "$(running)" "$all"
    is "$(signed_in)" 200
    grep -Fxq 'phones=192.168.255.254' "$BUNNY_UI_STATE_DIR/settings"
    ui restore "$first"
    is "$(running)" "$all"
    sed -i "s/^phones=.*/phones=$bridge/" "$BUNNY_UI_STATE_DIR/settings"
    ui up
    is "$(docker port "$project-phones-1")" "$phone_port/tcp -> $bridge:$phone_port"
    # Older releases have no program for this container.
    make_version 9 '' '1i raise ImportError' runtime/phone_port.py
    publish 9 9 9 > /dev/null
    BUNNY_UI_IMAGE=$registry/bunny-ui:9 ui up
    says 'this version of BunnyUI is too old for phones on your home network, so they wait until the next update'
    is "$(running)" "$all"
    grep -Fxq "phones=$bridge" "$BUNNY_UI_STATE_DIR/settings"
    BUNNY_UI_IMAGE=$registry/bunny-ui:9 refused 'too old for --phones, so phones stay off.' up --phones "$bridge"
    ui backup
    older=$(saved)
    BUNNY_UI_IMAGE=$registry/bunny-ui:1 ui up
    is "$(running)" 'app connectors database phones publisher worker'
    ui restore "$older"
    is "$(docker inspect --format '{{.Config.Image}}' "$project-app-1")" "$registry/bunny-ui@$(digest 9)"
    [[ $(docker ps --filter "name=$project-phones-1" --quiet) == '' ]]
    BUNNY_UI_IMAGE=$registry/bunny-ui:1 ui up
    is "$(docker port "$project-phones-1")" "$phone_port/tcp -> $bridge:$phone_port"
    ui up --phones off
    is "$(running)" "$all"
    if answer 2>/dev/null; then exit 1; fi
}

part_button() {
    step 'The button on the page runs the same update'
    # Stand-ins for systemd: this account gets no units.
    mkdir "$work/systemd"
    for program in systemctl loginctl systemd-run; do
        printf '#!/bin/sh\necho yes\n' > "$work/systemd/$program"
        chmod +x "$work/systemd/$program"
    done
    # The button refuses a variable that an update could not know.
    export -n "${!BUNNY_UI_TEST_@}"
    export PATH=$work/systemd:$PATH
    ui up --update-button
    # Ask from inside the app, which sees the directory of the button without the right to write.
    button() { # PYTHON
        docker exec "$project-app-1" python -c "
from pathlib import Path
from bunnyui.runtime.updater_link import HostUpdater
button = HostUpdater(Path('/run/bunnyui-updater'))
$1"
    }
    press() {
        rm -f "$BUNNY_UI_STATE_DIR/updater.last"
        button 'button.start(); print(button.run().state)' > "$work/output"
        says running
        flock "$BUNNY_UI_STATE_DIR/updater.lock" true
    }
    if docker exec "$project-app-1" touch /run/bunnyui-updater/new 2>/dev/null; then exit 1; fi
    systemd-socket-activate --accept --inetd --listen="$BUNNY_UI_STATE_DIR/updater/socket" \
        -E HOME -E PATH -E BUNNY_UI_STATE_DIR -E DOCKER_CONFIG -E GIT_CONFIG_GLOBAL \
        "$work/checkout/deploy/compose.sh" update-helper 2> "$work/helper" &
    listener=$!
    wait_for -S "$BUNNY_UI_STATE_DIR/updater/socket"
    release 5
    press
    is "$(button 'run = button.run(); print(run.state, run.returned, run.back)')" 'failed True None'
    settled 1 1
    same_data
    release 8
    press
    is "$(button 'print(button.run())')" None
    settled 8 8
    is "$(days)" 41
    grep -Fq 'BunnyUI now has version v0.9.8.' "$work/helper"

    step 'The helper finishes a return that was cut off, and begins one that is needed'
    ui restore "$(<"$BUNNY_UI_STATE_DIR/last-backup")"
    sign_in
    finish() {
        # Each press allows one finish, and nobody has pressed again.
        rm -f "$BUNNY_UI_STATE_DIR/updater.boot"
        ui update-helper finish
    }
    release 5
    for moment in data stage-1; do
        git -C "$work/checkout" reset --quiet --hard "$(commit_of 1)"
        if [[ $moment == data ]]; then
            cut_off data update
            at_stage 2
        else
            kill_when at_stage 1
        fi
        finish
        is "$(button 'run = button.run(); print(run.state, run.returned, run.back)')" 'failed True None'
        settled 1 "$(present)"
        is "$(schema)" "$head"
        is "$(days)" 41
    done

    step 'The helper finishes an update that a power failure interrupted'
    git -C "$work/checkout" reset --quiet --hard "$(commit_of 1)"
    release 8
    kill_when at_stage 1
    finish
    is "$(button 'print(button.run())')" None
    settled 8 8
    is "$(days)" 41

    step 'Without the button, nothing of it stays'
    kill "$listener"; wait "$listener" 2>/dev/null || true; listener=
    # After a start that failed, the old containers still need the directory of the button.
    BUNNY_UI_IMAGE=$registry/bunny-ui:missing refused 'Docker could not get' up --update-button off
    docker restart "$project-app-1" > /dev/null
    ui up
    is "$(find "$HOME/.config" "$BUNNY_UI_STATE_DIR" -name 'bunny-ui-*' -o -name 'updater*')" ''
    if button 'button.start()' 2>/dev/null; then exit 1; fi
    is "$(running)" "$all"
}

"part_$part"
printf '\nPart %s passed on %s.\n' "$part" "$commit_tested"
