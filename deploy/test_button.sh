#!/usr/bin/env bash
# Check the update button with stand-ins for systemd and Docker. Nothing here changes the units
# of this account, starts a container, or contacts a registry.
set -euo pipefail

source_dir=$(cd -- "$(dirname -- "$0")/.." && pwd -P)
work=$(realpath -- "$(mktemp -d "${TMPDIR:-/tmp}/bunny-button.XXXXXX")")
listener=
trap '[[ -z $listener ]] || kill "$listener" 2>/dev/null || true; rm -rf -- "$work"' EXIT
mkdir -m 700 "$work"/{bin,home,state,calls,run}
docker=$(command -v docker)
export HOME=$work/home BUNNY_UI_STATE_DIR=$work/state XDG_RUNTIME_DIR=$work/run PATH=$work/bin:$PATH
unset DOCKER_HOST DOCKER_CONTEXT XDG_CONFIG_HOME BUNNY_UI_IMAGE
# The installer checks that the port is free, and BunnyUI can run on this computer.
BUNNY_UI_APP_PORT=$(python3 -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])')
export BUNNY_UI_APP_PORT
state=$BUNNY_UI_STATE_DIR
units=$HOME/.config/systemd/user
id=$(printf '%s' "$state" | sha256sum | cut -c1-12)

git init --quiet --initial-branch main "$work/checkout"
cp -R "$source_dir/deploy" "$work/checkout/"
git -C "$work/checkout" add .
git -C "$work/checkout" -c user.name=Test -c user.email=test@example.invalid commit --quiet -m one
installer=$work/checkout/deploy/compose.sh

fake() { # NAME, with its script on standard input
    { printf '#!/usr/bin/env bash\necho "$*" >> %q\n' "$work/calls/$1"; cat; } > "$work/bin/$1"
    chmod +x "$work/bin/$1"
}
image=ghcr.io/nearlcrews/bunny-ui@sha256:$(printf '%064d' 1)
fake docker <<EOT
case "\$1" in
    version) echo amd64 ;;
    context) echo unix:///run/fictional.sock ;;
    compose)
        case " \$* " in
            *' config '*) exec $docker "\$@" ;;
            *' down '*) [[ ! -e $work/no-down ]] ;;
            *pg_database_size*) echo 1 ;;
            *to_regclass*) echo there ;;
            *alembic_version*) echo 1 ;;
            *evidence_state*) echo '1|t' ;;
            *' df '*) printf 'Filesystem\n/dev/x 9 9 999999999 1%% /\n' ;;
        esac
        ;;
    image)
        case "\$*" in
            *Architecture*) echo amd64 ;;
            *.version*) echo v0.1.7 ;;
            *.revision*) printf '%040d\n' 1 ;;
            *) echo "sha256:1 $image" ;;
        esac
        ;;
    pull)
        echo "\${BUNNY_UI_APP_PORT:-} \${BUNNY_UI_VIRTUAL_NODE_HOST_ADDRESS:-}" > "$work/calls/start"
        [[ -e $work/images ]]
        ;;
    # An installation from before the settings file.
    ps) [[ ! -e $work/older ]] || echo older ;;
    inspect) [[ "\$*" != *PortBindings* ]] || echo 4199 ;;
    run) exit 1 ;;
    volume) exit 0 ;;
esac
EOT
# It keeps the links that systemd makes, so that a test sees what stays behind.
fake systemctl <<EOT
shift
case "\$1" in
    show-environment) [[ ! -e $work/no-systemd ]] ;;
    start) [[ ! -e $work/no-start ]] ;;
    is-active) [[ ! -e $work/dead ]] ;;
    enable)
        [[ ! -e $work/no-enable ]] || exit 1
        mkdir -p $units/sockets.target.wants $units/default.target.wants
        ln -sf ../\$2 $units/sockets.target.wants/\$2
        ln -sf ../\$3 $units/default.target.wants/\$3
        ;;
esac
EOT
fake loginctl <<EOT
[[ -e $work/no-linger ]] && echo no || echo yes
EOT
fake systemd-run <<EOT
[[ ! -e $work/no-docker ]]
EOT

says() { grep -Fq -- "$1" "$work/output" || { echo "Missing: $1" >&2; cat "$work/output" >&2; exit 1; }; }
# The stand-in for Docker gets no image, so each start ends there or before.
up() { if "$installer" up "$@" > "$work/output" 2>&1; then exit 1; fi; }
no_units() {
    [[ -z $(find "$units" -name 'bunny-ui-*' 2>/dev/null) && ! -e $state/updater ]]
    [[ -z $(find "$state" -name 'updater*') ]]
}

echo '== Every reason against the button stops the start before any change'
for reason in no-systemd:'does not run systemd' no-linger:'sudo loginctl enable-linger' \
    no-docker:'systemd cannot use Docker' ; do
    touch "$work/${reason%%:*}"
    up --update-button
    says "${reason#*:}"
    says 'The update button cannot work here'
    rm "$work/${reason%%:*}"
    no_units
done
touch "$work/no-enable"
up --update-button
says 'The update button cannot work here.'
rm "$work/no-enable"
BUNNY_UI_BLUETOOTH_RESERVED_ADDRESSES=fictional up --update-button
says 'BUNNY_UI_BLUETOOTH_RESERVED_ADDRESSES, which is set only in this terminal'
up --update-button --build
says 'built on this computer'
git -C "$work/checkout" switch --quiet --create other
up --update-button
says 'does not follow new versions'
git -C "$work/checkout" switch --quiet main
mkdir -m 700 "$work/with space"
BUNNY_UI_STATE_DIR="$work/with space" up --update-button
says 'a space or a special character'
up --build --usb extra --update-button
says 'Put --update-button directly after up.'
if [[ $(id -u) != 0 ]]; then [[ ! -e $state/installed ]]; fi

echo '== The units belong to this installation, and are valid'
rm -rf "$units" "$state/updater"
up --update-button
says 'could not get'
for unit in "bunny-ui-update-$id.socket" "bunny-ui-update-$id@.service" "bunny-ui-finish-$id.service"; do
    [[ -f $units/$unit ]]
done
grep -Fq "BUNNY_UI_STATE_DIR=$state $installer update-helper" "$units/bunny-ui-update-$id@.service"
grep -Fq 'DOCKER_HOST=unix:///run/fictional.sock' "$units/bunny-ui-finish-$id.service"
# One of the two files is enough.
for file in update stopped; do
    grep -Fxq "ConditionPathExists=|$state/$file" "$units/bunny-ui-finish-$id.service"
done
# Each unit that runs a command ends at some time, and then tells the page.
for unit in "bunny-ui-update-$id@.service" "bunny-ui-finish-$id.service"; do
    grep -Fxq RuntimeMaxSec=6h "$units/$unit"
    # With this variable, a start would leave the return to an update that is not there.
    grep -q '^ExecStart=.*env -i ' "$units/$unit"
    if grep -q BUNNY_UI_UPDATE_RUN "$units/$unit"; then exit 1; fi
    grep -q '^ExecStopPost=.* update-helper ended$' "$units/$unit"
done
if command -v systemd-analyze > /dev/null; then
    systemd-analyze --user verify "$units/bunny-ui-update-$id.socket" \
        "$units/bunny-ui-update-$id@.service" "$units/bunny-ui-finish-$id.service"
fi

echo '== A remembered button stays, and a later problem only leaves it out'
mkdir "$state/secrets"
printf false > "$state/secrets/fixture_mode"
echo update_button=on > "$state/settings"
: > "$work/calls/systemctl"
up
if grep -Eq 'reload|enable|start ' "$work/calls/systemctl"; then exit 1; fi
# A socket that stopped for good is started again.
touch "$work/dead"
: > "$work/calls/systemctl"
up
rm "$work/dead"
grep -Fqx -- "--user reset-failed bunny-ui-update-$id.socket" "$work/calls/systemctl"
grep -Fqx -- "--user start bunny-ui-update-$id.socket" "$work/calls/systemctl"
app() {
    "$installer" config --format json | python3 -c '
import json, sys
app = json.load(sys.stdin)["services"]["app"]
mounts = [v for v in app["volumes"] if v["target"] == "/run/bunnyui-updater"]
print(app["environment"]["BUNNY_UI_UPDATE_COMMAND"])
print([(v["source"], v["read_only"]) for v in mounts], app["environment"].get("BUNNY_UI_UPDATE_LOG"))'
}
app > "$work/output"
says "cd $work/checkout && BUNNY_UI_STATE_DIR=$state ./deploy/compose.sh update"
says "[('$state/updater', True)] $state/update.log"
# The installer refuses to update its own build, so the page names what does.
echo "app=sha256:$(printf '%064d' 1)" > "$state/installed"
BUNNY_UI_PUBLISHER_IMAGE=fictional app > "$work/output"
says "cd $work/checkout && git pull && BUNNY_UI_STATE_DIR=$state ./deploy/compose.sh up --build"
rm "$state/installed"
touch "$work/no-linger"
up
says 'The update button is left out. An update would stop when you sign out.'
rm "$work/no-linger"
# After a failure, the next start tries again.
rm "$units/bunny-ui-update-$id.socket"
touch "$work/no-enable"
up
says 'The update button is left out.'
rm "$work/no-enable"
up
[[ -f $units/bunny-ui-update-$id.socket ]]
# An update that the button started must not stop its own socket.
echo changed >> "$units/bunny-ui-update-$id.socket"
: > "$work/calls/systemctl"
BUNNY_UI_BUTTON_RUN=true up
grep -Fq 'daemon-reload' "$work/calls/systemctl"
if grep -Fq 'stop' "$work/calls/systemctl"; then exit 1; fi

# The installer starts itself again with variables of its own, and the button stays.
env BUNNY_UI_GIVEN_NAMES="BUNNY_UI_STATE_DIR " BUNNY_UI_AFTER_RETURN=1 "$installer" up > "$work/output" 2>&1 || true
if grep -Fq 'The update button is left out' "$work/output"; then exit 1; fi
BUNNY_UI_FICTIONAL=1 up
says 'would not know BUNNY_UI_FICTIONAL'

echo '== An update that finds nothing newer forgets the result of the last one'
touch "$work/images"
echo "app=$image" > "$state/installed"
mkdir -p "$state/updater"
echo state=failed > "$state/updater/status"
BUNNY_UI_BUTTON_RUN=true "$installer" update > "$work/output" 2>&1 || { cat "$work/output" >&2; exit 1; }
says 'already has the newest version, v0.1.7'
[[ -e $state/updater/status ]]
"$installer" update > "$work/output" 2>&1 || { cat "$work/output" >&2; exit 1; }
[[ ! -e $state/updater/status ]]
rm "$work/images" "$state/installed"

echo '== Off and down leave nothing behind, and keep the units of another installation'
other=$units/bunny-ui-update-000000000000.socket
touch "$other"
gone() {
    [[ $(find "$units" -name 'bunny-ui-*') == "$other" && -z $(find "$state" -name 'updater.*') ]]
    grep -Fq "disable --now bunny-ui-update-$id.socket bunny-ui-finish-$id.service" "$work/calls/systemctl"
}
touch "$state"/updater.{last,lock,report,boot} "$state/updater/status"
echo BUNNY_UI_APP_PORT=4199 >> "$state/settings"
# This start fails. The choice stays, and so does the directory that an old container needs.
BUNNY_UI_APP_PORT=4198 up --update-button off
gone
[[ $(<"$state/settings") == BUNNY_UI_APP_PORT=4199 && -d $state/updater && -z $(ls -A "$state/updater") ]]
up
gone
BUNNY_UI_APP_PORT=4198 up --update-button
[[ $(sort "$state/settings" | xargs) == 'BUNNY_UI_APP_PORT=4199 update_button=on' ]]
: > "$work/calls/systemctl"
touch "$state"/updater.{last,lock,report,boot}
# A person who stops BunnyUI wants it to stay off, also in the middle of an interrupted change.
# Without the unit and its link, nothing starts it with the computer.
echo returned > "$state/stopped"
echo stage=1 > "$state/update"
"$installer" down > "$work/output" 2>&1
gone
[[ ! -e $state/updater && ! -e $state/stopped ]]
rm "$state/update"
# The next start installs it again.
up
[[ -f $units/bunny-ui-update-$id.socket && -d $state/updater ]]
# Docker failed, so its containers stay, and the button too.
touch "$work/no-down"
if "$installer" down > "$work/output" 2>&1; then exit 1; fi
rm "$work/no-down"
[[ -f $units/bunny-ui-update-$id.socket && -d $state/updater ]]
"$installer" down > /dev/null 2>&1
rm "$state/settings"
: > "$work/calls/systemctl"
"$installer" down > /dev/null 2>&1
[[ ! -s $work/calls/systemctl ]]

echo '== A first start that fails keeps the button, and nothing else that it was to change'
touch "$work/older"
fake ip <<< 'echo "2: eth0 inet 192.168.9.9/24 scope global eth0"'
BUNNY_UI_APP_PORT=4198 up --phones 192.168.9.9 --update-button
[[ $(<"$work/calls/start") == '4198 192.168.9.9' ]]
: > "$work/calls/docker"
(unset BUNNY_UI_APP_PORT; up)
[[ $(<"$work/calls/start") == '4199 ' && -f $units/bunny-ui-update-$id.socket ]]
if grep -Fq 'left out' "$work/output"; then exit 1; fi
grep -Fq compose.updater.yaml "$work/calls/docker"
up --update-button off
up
[[ $(find "$units" -name 'bunny-ui-*') == "$other" ]]
rm "$work/older" "$work/bin/ip" "$work/calls/ip"

command -v systemd-socket-activate > /dev/null || { echo 'No systemd here: the helper was not tried.'; exit; }
echo '== The helper: one word starts one command, and its end is kept'
# A stand-in for the installer runs the real helper, and a command that the test chooses.
cat > "$installer" <<EOT
#!/usr/bin/env bash
set -euo pipefail
umask 077
state=$state state_hash=$id deploy_dir=$work/checkout/deploy root=$work/checkout BUNNY_UI_UID=$(id -u) self=./x
declare -A settings=()
[[ ! -e $work/phones ]] || settings[phones]=192.168.9.9
$(sed -n '/^has_address()/,/^}/p' "$source_dir/deploy/compose.sh")
source "\$deploy_dir/update-button.sh"
case "\$1 \${2:-}" in
    'update-helper ') answer_button ;;
    'update-helper ended') after_button ;;
    'update-helper finish') finish_update ;;
    *) echo "\$1" >> "\$state/runs"; source "\$state/behavior" ;;
esac
EOT
mkdir -p "$state/updater"
: > "$state/runs"
echo 'echo working; sleep 2' > "$state/behavior"
systemd-socket-activate --accept --inetd --listen="$state/updater/socket" \
    -E HOME -E PATH "$installer" update-helper 2> "$work/log" &
listener=$!
for _ in {1..100}; do
    [[ ! -S $state/updater/socket ]] || break
    sleep 0.1
done
[[ -S $state/updater/socket ]] || { cat "$work/log" >&2; exit 1; }
talk() { # WORD [WAIT]
    python3 - "$state/updater/socket" "$1" "${2:-0}" <<'EOT'
import socket, sys, time
with socket.socket(socket.AF_UNIX) as connection, connection.makefile("rb") as answers:
    connection.settimeout(15)
    connection.connect(sys.argv[1])
    assert answers.readline() == b"ready\n"
    time.sleep(float(sys.argv[3]))
    try:
        connection.sendall(sys.argv[2].encode() + b"\n")
        print(answers.readline().decode().strip() or "nothing")
    except OSError:
        print("nothing")
EOT
}
is() { [[ $1 == "$2" ]] || { echo "Expected $2, and got $1" >&2; exit 1; }; }
value() { sed -n "s/^$1=//p" "$state/updater/status"; }
runs() { wc -l < "$state/runs"; }
ended() { # Wait until no update runs.
    sleep 0.3
    flock "$state/updater.lock" true
}
is "$(talk 'rm -rf /')" nothing
is "$(talk 'update now')" nothing
is "$(talk update 6)" nothing
# The connection ends, or waits too long, in the middle of the word.
for wait in 0 6; do
    python3 - "$state/updater/socket" "$wait" <<'EOT'
import socket, sys, time
with socket.socket(socket.AF_UNIX) as connection:
    connection.settimeout(15)
    connection.connect(sys.argv[1])
    assert connection.recv(6) == b"ready\n"
    connection.sendall(b"update")
    time.sleep(float(sys.argv[2]))
    connection.shutdown(socket.SHUT_WR)
    assert connection.recv(16) == b""
EOT
done
[[ ! -e $state/updater.last ]]
is "$(runs)" 0
is "$(talk update)" started
is "$(value state)" running
is "$(talk update)" busy
ended
[[ ! -e $state/updater/status ]]
is "$(talk update)" wait
is "$(runs)" 1
again() { echo 1 > "$state/updater.last"; echo "$1" > "$state/behavior"; is "$(talk update)" started; ended; }

# shellcheck disable=SC2016
again 'printf "reason=It broke. The lines above say why. To return to the version from before, run: ./x up\nback=./x up\n" >> "$BUNNY_UI_REPORT"; exit 1'
is "$(value state) $(value reason)" 'failed It broke. The messages say why.'
is "$(value back)" "cd $work/checkout && ./x up"
# shellcheck disable=SC2016
again 'printf "reason=It broke. Run: ./x up\nback=./x up\n" >> "$BUNNY_UI_REPORT"; exit 1'
is "$(value reason)" 'It broke.'
# shellcheck disable=SC2016
again 'printf "returned=true\nreason=It did not work.\n" >> "$BUNNY_UI_REPORT"; exit 1'
is "$(value returned) $(value back)" 'true '
# shellcheck disable=SC2016
again 'kill -9 $$'
is "$(value state) $(value reason)" 'failed The update stopped before its end.'
again true
[[ ! -e $state/updater/status ]]
# This update finished an older return first, and then it brought the new version.
# shellcheck disable=SC2016
again 'echo returned=true >> "$BUNNY_UI_REPORT"'
[[ ! -e $state/updater/status ]]
echo true > "$state/behavior"

# Another command of the installer runs, so nothing starts, and the pause does not begin.
rm "$state/updater.last"
exec 9> "$state/install.lock"
flock 9
is "$(talk update 2> /dev/null)" busy
[[ ! -e $state/updater.last ]]
exec 9>&-
# The disk is full at the end. The page must not say "running" for hours.
# shellcheck disable=SC2016
again 'mkdir "$state/updater/status.new"; exit 1'
[[ ! -e $state/updater/status ]]
printf 'state=running\nstarted=1\nboot=x\n' > "$state/updater/status"
"$installer" update-helper ended
[[ ! -e $state/updater/status ]]
is "$(rm "$state/updater.last"; talk update)" nothing
[[ ! -e $state/updater.last ]]
rmdir "$state/updater/status.new"
echo true > "$state/behavior"
echo 1 > "$state/updater.last"

echo '== A helper that was killed, and a start after a power failure'
"$installer" update-helper ended
[[ ! -e $state/updater/status ]]
killed() {
    printf 'state=running\nstarted=1\nboot=x\n' > "$state/updater/status"
    : > "$work/calls/systemctl"
    "$installer" update-helper ended 2> "$work/output"
    is "$(value state)" failed
    says "If BunnyUI does not start again, run: cd $work/checkout && ./x up"
}
starts() { grep -cFx -- "--user start --no-block bunny-ui-finish-$id.service" "$work/calls/systemctl" || true; }
killed
is "$(starts)" 0
: > "$state/runs"
"$installer" update-helper finish
is "$(runs)" 0
echo stage=1 > "$state/update"
# A normal end left no result, or its own, and starts nothing.
: > "$work/calls/systemctl"
rm "$state/updater/status"
"$installer" update-helper ended
for end in returned=true 'reason=It broke.'; do
    printf 'state=failed\nstarted=1\nboot=x\n%s\n' "$end" > "$state/updater/status"
    "$installer" update-helper ended
    grep -Fxq "$end" "$state/updater/status"
done
is "$(starts)" 0
# While the computer shuts down, systemd refuses, and the next start can still finish the update.
touch "$work/no-start"
killed
rm "$work/no-start"
is "$(starts)" 1
[[ ! -e $state/updater.boot ]]
killed
is "$(starts)" 1
"$installer" update-helper finish
is "$(<"$state/runs")" up
[[ ! -e $state/updater/status ]]
# If this was killed too, it does not begin again, until the next press or the next start.
killed
is "$(starts)" 0
"$installer" update-helper finish
is "$(runs) $(value state)" '1 failed'
# The new version was to start, but the start returned to the old one, and says so in its report.
# If only a command helps, the page has it as soon as the app runs again.
for code in 0 1; do
    rm "$state/updater.boot"
    # shellcheck disable=SC2016
    echo "echo returned=true >> \"\$BUNNY_UI_REPORT\"; exit $code" > "$state/behavior"
    "$installer" update-helper finish
    is "$(value state) $(value returned) $(value back)" 'failed true '
done
rm "$state/updater.boot"
cat > "$state/behavior" <<'EOT'
printf '%s\n' 'reason=It broke.' 'back=./x restore y' >> "$BUNNY_UI_REPORT"
exit 1
EOT
"$installer" update-helper finish
is "$(value state) $(value returned) $(value back)" "failed  cd $work/checkout && ./x restore y"
# From these stages, a start takes the version from before, and the page says so.
# shellcheck disable=SC2016
echo 'cp "$state/updater/status" "$state/during"' > "$state/behavior"
for file in update:stage=0 update:stage=2 stopped:returned; do
    rm -f "$state/update" "$state/stopped"
    echo "${file#*:}" > "$state/${file%%:*}"
    : > "$state/runs"
    rm "$state/updater.boot"
    "$installer" update-helper finish
    grep -Fxq state=running "$state/during"
    is "$(runs) $(value state) $(value returned)" '1 failed true'
done
# The press was long ago, but the finish works now, so the page waits for it.
is "$(sed -n 's/^started=//p' "$state/during")" 1
(( $(date +%s) - $(sed -n 's/^written=//p' "$state/during") < 60 ))
# While the update is open, that word belongs to something older.
echo stage=1 > "$state/update"
rm "$state/updater.boot"
"$installer" update-helper finish
[[ ! -e $state/updater/status ]]
rm "$state/stopped"
: > "$state/runs"
echo other-boot > "$state/updater.boot"
echo 'exit 1' > "$state/behavior"
"$installer" update-helper finish
is "$(runs) $(value state) $(value returned)" '1 failed '

echo '== A start after a power failure waits for the address of the phones, but not for ever'
echo true > "$state/behavior"
rm "$state/update"
touch "$state/stopped"
touch "$work/phones"
fake sleep < /dev/null
fake ip <<EOT
[[ \$(wc -l < "$work/calls/ip") -lt 3 ]] || echo '2: eth0 inet 192.168.9.9/24 scope global eth0'
EOT
finish() {
    : > "$state/runs"
    : > "$work/calls/sleep"
    echo other-boot > "$state/updater.boot"
    "$installer" update-helper finish 2> "$work/output"
    says "If it does not start, run: cd $work/checkout && ./x up"
    is "$(<"$state/runs")" up
    # That was no update, so the page has nothing to say about one.
    [[ ! -e $state/updater/status ]]
}
finish
is "$(wc -l < "$work/calls/sleep")" 2
fake ip <<< 'echo "1: lo inet 127.0.0.1/8 scope host lo"'
finish
is "$(wc -l < "$work/calls/sleep")" 30

echo '== A backup that was cut off is no update, and Docker can be missing'
echo 'exit 1' > "$state/behavior"
finish
# The update was cut off before it changed anything, so its end stays on the page.
printf 'state=failed\nstarted=1\nboot=x\n' > "$state/updater/status"
echo other-boot > "$state/updater.boot"
"$installer" update-helper finish 2> "$work/output"
is "$(value state)" failed
rm "$state/updater/status"
fake docker <<< 'exit 1'
: > "$state/runs"
: > "$work/calls/sleep"
echo other-boot > "$state/updater.boot"
"$installer" update-helper finish 2> "$work/output"
says "so BunnyUI is not started again. Run: cd $work/checkout && ./x up"
is "$(runs) $(wc -l < "$work/calls/sleep")" '0 120'
# This counts as the one try of this start of the computer.
"$installer" update-helper finish
is "$(wc -l < "$work/calls/sleep")" 120
rm "$work/bin/sleep"
grep -Fq 'An administrator started an update from the page.' "$work/log"
echo 'The update button works.'
