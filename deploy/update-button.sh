# shellcheck shell=bash
# shellcheck disable=SC2154 # compose.sh reads this file and sets what it uses.
#
# The button for updates on the web page. systemd listens on a private socket for this account.
# A connection can only start the command "update" of this installer. No container gets the socket
# of Docker, and the app sees the directory of the button without the right to write in it.

button_dir=$state/updater
button_lock=$state/updater.lock
button_last=$state/updater.last
button_report=$state/updater.report
button_boot=$state/updater.boot
button_unit=bunny-ui-update-${state_hash:0:12}
finish_unit=bunny-ui-finish-${state_hash:0:12}
units=$HOME/.config/systemd/user
# The page names these 10 minutes too, in the text of update_wait.
button_pause=600
# STOPPED in updater_link.py says the same.
cut_off='The update stopped before its end.'
# An update does not need these from the terminal: they are kept elsewhere, or come from here.
known_names="BUNNY_UI_STATE_DIR BUNNY_UI_ENABLE_PUBLISHER BUNNY_UI_IMAGE BUNNY_UI_PUBLISHER_IMAGE"
known_names+=" BUNNY_UI_REPORT BUNNY_UI_UPDATE_RUN BUNNY_UI_BUTTON_RUN"

# These lines go to the journal of systemd, which adds the time.
note() {
    printf 'BunnyUI update button: %s\n' "$1" >&2
}

# Say why the button cannot work here. Without a reason, this returns 1.
button_problem() {
    local name safe='^[A-Za-z0-9/._+@,-]+$'
    for name in $BUNNY_UI_GIVEN_NAMES; do
        case " $known_names ${settings_names[*]} " in
            *" $name "*) ;;
            *)
                printf 'An update from the page would not know %s, which is set only in this terminal.' "$name"
                return 0
                ;;
        esac
    done
    if [[ $build_checkout == true || ${BUNNY_UI_IMAGE:-${installed[app]:-}} == sha256:* ]]; then
        printf 'This version was built on this computer, and the button only gets finished releases.'
    elif [[ $(repo symbolic-ref --quiet HEAD 2>/dev/null) != refs/heads/main ]]; then
        printf 'This folder does not follow new versions.'
    elif [[ ! $root$state$HOME =~ $safe ]] || (( ${#button_dir} > 90 )); then
        printf 'A folder of this installation has a name that is too long, or has a space or a special character.'
    elif ! systemctl --user show-environment > /dev/null 2>&1; then
        printf 'This computer does not run systemd for this account.'
    elif [[ $(loginctl show-user "$(id -un)" --property=Linger --value 2>/dev/null) != yes ]]; then
        printf 'An update would stop when you sign out. To prevent this, run: sudo loginctl enable-linger %s   Then repeat this command.' "$(id -un)"
    else
        return 1
    fi
}

# The units run with these variables, and with no others of the account.
button_environment() {
    local folder path=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin program
    for program in docker git; do
        folder=$(dirname -- "$(command -v "$program")")
        [[ :$path: == *":$folder:"* ]] || path+=:$folder
    done
    printf '/usr/bin/env -i HOME=%s USER=%s PATH=%s XDG_RUNTIME_DIR=%s DOCKER_HOST=%s BUNNY_UI_STATE_DIR=%s' \
        "$HOME" "$(id -un)" "$path" "${XDG_RUNTIME_DIR:-/run/user/$BUNNY_UI_UID}" "$endpoint" "$state"
}

# Write a unit, and remember whether it is a new one.
write_unit() { # NAME
    local text
    text=$(cat)
    [[ ! -f $units/$1 || $(<"$units/$1") != "$text" ]] || return 0
    printf '%s\n' "$text" > "$units/$1"
    units_changed=true
}

# Six hours are also the limit of the app: LONGEST_RUN in updater_link.py.
install_button() {
    local run units_changed=false
    run="$(button_environment) $deploy_dir/compose.sh update-helper"
    mkdir -p -- "$units" "$button_dir"
    write_unit "$button_unit.socket" <<EOT
[Unit]
Description=Update button of BunnyUI in $root

[Socket]
ListenStream=$button_dir/socket
SocketMode=0600
Accept=yes
MaxConnections=4

[Install]
WantedBy=sockets.target
EOT
    write_unit "$button_unit@.service" <<EOT
[Unit]
Description=Update of BunnyUI in $root
CollectMode=inactive-or-failed

[Service]
Type=exec
ExecStart=$run
# This also runs after a program that was killed.
ExecStopPost=$run ended
StandardInput=socket
StandardOutput=journal
StandardError=journal
IgnoreSIGPIPE=no
RuntimeMaxSec=6h
EOT
    write_unit "$finish_unit.service" <<EOT
[Unit]
Description=Start BunnyUI after an interruption in $root
ConditionPathExists=|$state/update
ConditionPathExists=|$state/stopped

[Service]
Type=exec
ExecStart=$run finish
ExecStopPost=$run ended
IgnoreSIGPIPE=no
RuntimeMaxSec=6h

[Install]
WantedBy=default.target
EOT
    if [[ $units_changed == false ]]; then
        systemctl --user is-active --quiet "$button_unit.socket" && return 0
        # Too many connections can stop it for good.
        systemctl --user reset-failed "$button_unit.socket" 2>/dev/null || true
        systemctl --user start "$button_unit.socket"
        return $?
    fi
    if systemctl --user daemon-reload &&
        # The socket stays as it is while an update runs that it started.
        { [[ -n ${BUNNY_UI_BUTTON_RUN:-} ]] || systemctl --user stop "$button_unit.socket"; } &&
        systemctl --user enable "$button_unit.socket" "$finish_unit.service" &&
        systemctl --user start "$button_unit.socket"; then
        return 0
    fi
    # The next start tries again.
    rm -f -- "$units/$button_unit.socket"
    return 1
}

# The units must reach Docker and Git with their own variables, and not with those of this terminal.
try_button() {
    local run
    run=$(button_environment)
    # shellcheck disable=SC2086 # The paths have no spaces.
    systemd-run --user --quiet --collect --wait --pipe $run \
        sh -c 'docker version && docker compose version && git --version' > /dev/null
}

# Turning the button off, or stopping BunnyUI, leaves no unit behind. The names hold the identity
# of this installation, so those of another one stay. The empty directory stays as long as a
# container can have it, because Docker does not start one whose directory is gone.
remove_button() {
    local parts=("$units/$button_unit.socket" "$units/$button_unit@.service" "$units/$finish_unit.service"
        "$units/sockets.target.wants/$button_unit.socket" "$units/default.target.wants/$finish_unit.service")
    if [[ -e ${parts[0]} || -e ${parts[1]} || -e ${parts[2]} || -L ${parts[3]} || -L ${parts[4]} ]]; then
        systemctl --user disable --now "$button_unit.socket" "$finish_unit.service" || true
        rm -f -- "${parts[@]}"
        systemctl --user daemon-reload || true
        systemctl --user reset-failed "$button_unit*" "$finish_unit.service" 2>/dev/null || true
    fi
    rm -f -- "${button_dir:?}"/* "$button_lock" "$button_last" "$button_report" "$button_boot"
}

# Keep only this choice, now that the units match it. The other settings of this start count after
# it has worked. Without a file, the next start reads them from the older containers, so make none.
save_button() { # ON_OR_OFF
    local -A kept=()
    [[ -e $state/settings ]] || return 0
    read_values "$state/settings" kept
    unset 'kept[update_button]'
    # shellcheck disable=SC2034 # write_values reads it by its name.
    [[ $1 == off ]] || kept[update_button]=on
    write_values "$state/settings" kept
}

# After a start that worked, or a stop, no container has the directory of a button that is off.
forget_button() {
    [[ -n ${settings[update_button]:-} ]] || rm -rf -- "$button_dir"
}

# What the last update said no longer counts. The button writes its own result.
forget_result() {
    [[ -n ${BUNNY_UI_BUTTON_RUN:-} ]] || rm -f -- "$button_dir/status"
}

# Choose whether the app gets the button. With the option, a problem stops this start.
# Later, the same problem only leaves the button out.
choose_button() { # ON_OR_OFF_OR_EMPTY
    local problem
    button=false
    case "$1" in
        off)
            unset 'settings[update_button]'
            save_button off
            remove_button
            return 0
            ;;
        on) ;;
        *)
            # Without a file, an earlier start that failed has left only the units.
            if [[ ! -e $state/settings && -e $units/$button_unit.socket ]]; then settings[update_button]=on; fi
            [[ ${settings[update_button]:-} == on ]] || return 0
            ;;
    esac
    if problem=$(button_problem); then
        [[ $1 != on ]] || fail "The update button cannot work here. $problem"
        printf 'The update button is left out. %s\n' "$problem"
        return 0
    fi
    if [[ $1 == on ]] && ! try_button; then
        fail 'The update button cannot work here, because systemd cannot use Docker or Git for this account. If you were just added to the group docker, restart this computer.'
    fi
    if ! install_button; then
        [[ $1 != on ]] || fail 'The update button cannot work here. The lines above say why.'
        printf 'The update button is left out. The lines above say why.\n'
        return 0
    fi
    if [[ $1 == on ]]; then
        settings[update_button]=on
        save_button on
    fi
    # shellcheck disable=SC2034 # compose.sh reads it.
    button=true
}

# On a full disk, no result is better than an old one, which would say "running" for hours.
write_status() { # STATE [REASON] [BACK] [RETURNED]
    local text
    printf -v text 'state=%s\nstarted=%s\nwritten=%s\nboot=%s\n' "$1" "$(<"$button_last")" \
        "$(date +%s)" "$(</proc/sys/kernel/random/boot_id)"
    [[ -z ${2:-} ]] || printf -v text '%sreason=%.1500s\n' "$text" "$2"
    [[ -z ${3:-} ]] || printf -v text '%sback=%s\n' "$text" "$3"
    [[ -z ${4:-} ]] || text+=$'returned=true\n'
    if printf '%s' "$text" > "$button_dir/status.new" &&
        mv -- "$button_dir/status.new" "$button_dir/status"; then
        return 0
    fi
    note 'The result could not be written. Is the disk full?'
    rm -f -- "$button_dir/status"
    return 1
}

reported() { # NAME
    # A command that was killed has written no report.
    [[ ! -f $button_report ]] || sed -n "s/^$1=//p" "$button_report" | tail -n 1
}

in_folder() { # COMMAND
    printf 'cd %q && %s' "$root" "$1"
}

up_command() {
    in_folder "$self up"
}

# Run a command of this installer, and keep its end for the page.
run_for_page() { # COMMAND [LEADS_TO_OLD]
    local status=0 reason back
    rm -f -- "$button_report"
    note "$1 begins. Its messages follow."
    BUNNY_UI_REPORT=$button_report BUNNY_UI_BUTTON_RUN=true \
        "$deploy_dir/compose.sh" "$1" < /dev/null 7>&- || status=$?
    if (( status == 0 )); then
        # A start can end well because it returned to the version from before. An update that ends
        # well has the new version, also if it first finished an older return.
        if [[ $1 == up && ( $(reported returned) == true || ${2:-} == true ) ]]; then
            write_status failed '' '' true || true
        else
            rm -f -- "$button_dir/status"
        fi
        note "$1 has ended, and BunnyUI runs."
        return 0
    fi
    reason=$(reported reason)
    # The page shows where these lines are.
    reason=${reason//The lines above/The messages}
    back=$(reported back)
    if [[ -n $back ]]; then
        # The page shows this command on its own.
        reason=${reason%% To return to the *, run: *}
        reason=${reason%" Run: $back"}
        back=$(in_folder "$back")
    fi
    write_status failed "${reason:-$cut_off}" "$back" "$(reported returned)" || true
    note "$1 has ended with the code $status. ${reason:-It gave no reason.}"
}

# Without the lock, another helper works. It stays until this shell ends, or closes 7.
take_lock() {
    exec 7>"$button_lock"
    flock --nonblock 7
}

# Talk to the app. Standard input is the connection, and everything else goes to the journal.
answer_button() {
    local word='' now last
    exec >&2
    trap '' PIPE
    printf 'ready\n' >&0
    # A word without its end counts as nothing.
    IFS= read -r -t 5 -n 16 word || word=''
    if [[ $word != update ]]; then
        note 'A connection asked for nothing that the button knows.'
        return 0
    fi
    if ! take_lock; then
        note 'Refused, because an update is running.'
        printf 'busy\n' >&0
        return 0
    fi
    if ! flock --nonblock "$state/install.lock" true; then
        note 'Refused, because another command of the installer is running.'
        printf 'busy\n' >&0
        return 0
    fi
    now=$(date +%s)
    last=$(cat -- "$button_last" 2>/dev/null) || last=0
    if (( now >= last && now - last < button_pause )); then
        note 'Refused, because the last update started less than 10 minutes ago.'
        printf 'wait\n' >&0
        return 0
    fi
    if ! printf '%s\n' "$now" > "$button_last" || ! write_status running; then
        rm -f -- "$button_last"
        return 0
    fi
    note 'An administrator started an update from the page.'
    printf 'started\n' >&0 || true
    exec < /dev/null
    trap - PIPE
    run_for_page update
}

is_interrupted() {
    [[ -e $state/update || -e $state/stopped ]]
}

# At stage 0, nothing has changed. At stage 2, or with the word "returned", the return was cut off.
# From there, a start that works leads to the version from before, and that is no success.
leads_to_old() {
    if [[ -e $state/update ]]; then
        grep -Exq 'stage=[02]' "$state/update"
    else
        grep -Fxsq returned "$state/stopped"
    fi
}

# One finish belongs to one press and one start of this computer.
finish_mark() {
    printf '%s %s' "$(</proc/sys/kernel/random/boot_id)" "$(<"$button_last")"
}

is_finish_used() {
    [[ $(cat -- "$button_boot" 2>/dev/null) == "$(finish_mark)" ]]
}

# After a helper that was killed, nobody else tells the page, and BunnyUI can be off. So start the
# unit that finishes an update, but not after that unit itself. A normal end left another result.
after_button() {
    take_lock || return 0
    grep -sqx 'state=running' "$button_dir/status" || return 0
    note "$cut_off If BunnyUI does not start again, run: $(up_command)"
    write_status failed "$cut_off" || true
    is_interrupted && ! is_finish_used || return 0
    exec 7>&-
    # While this computer shuts down, systemd refuses this, and the next start of it does the same.
    systemctl --user start --no-block "$finish_unit.service" || true
}

wait_for_docker() {
    local try
    for (( try = 0; try < 120; try++ )); do
        if docker info > /dev/null 2>&1; then return 0; fi
        sleep 5
    done
    return 1
}

# The address for phones can come later than Docker. A unit of an account cannot wait for the
# network, and without the address, the phones would stay out until the next start.
wait_for_address() {
    local try
    [[ -n ${settings[phones]:-} ]] || return 0
    for (( try = 0; try < 30; try++ )); do
        if has_address "${settings[phones]}"; then return 0; fi
        sleep 2
    done
}

# After a power failure in the middle of an update or a backup, or a helper that was killed, BunnyUI
# can be off. Start it once. A wait for Docker that ends without it counts too, so nothing repeats.
finish_update() {
    local to_old=false about_update=false
    is_interrupted || return 0
    take_lock || return 0
    [[ -s $button_last ]] || date +%s > "$button_last"
    if is_finish_used; then return 0; fi
    finish_mark > "$button_boot"
    if ! wait_for_docker; then
        note "Docker did not answer for 10 minutes, so BunnyUI is not started again. Run: $(up_command)"
        return 0
    fi
    wait_for_address
    note "BunnyUI was interrupted. This starts it again. If it does not start, run: $(up_command)"
    if leads_to_old; then to_old=true; fi
    if [[ -e $state/update || $to_old == true ]]; then
        about_update=true
        write_status running || true
    elif [[ -e $button_dir/status ]]; then
        about_update=true
    fi
    run_for_page up "$to_old"
    # Only a backup was cut off, so the page has nothing to say about an update.
    [[ $about_update == true ]] || rm -f -- "$button_dir/status"
}
