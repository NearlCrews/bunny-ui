#!/usr/bin/env bash
# What the tests of the installer share. A test sets work and project, puts its checkout in
# $work/checkout, and has a function remove_all, which cleanup calls at the end.

# shellcheck disable=SC2154 # The test sets work.

step() { printf '\n== %s (%d s)\n' "$1" "$SECONDS"; }
ui() { "$work/checkout/deploy/compose.sh" "$@" > "$work/output" 2>&1 < /dev/null; }
says() { grep -Fq -- "$1" "$work/output" || { echo "Missing: $1" >&2; exit 1; }; }
is() { [[ $1 == "$2" ]] || { echo "Expected $2, and got $1" >&2; exit 1; }; }
sql() { docker exec "${project:?}-database-1" psql -U bunnyui -d bunnyui -v ON_ERROR_STOP=1 -Atqc "$1"; }
# Wait for what a program in the background makes, and not for ever.
wait_for() { # TEST_OPTION PATH
    for _ in {1..100}; do
        if test "$1" "$2"; then return; fi
        sleep 0.1
    done
    echo "Not there after 10 seconds: $2" >&2
    return 1
}

# An update runs in a session of its own, with everything that it started.
kill_update() {
    local run
    for run in $(pgrep -f "$work/checkout/deploy/compose.sh update\$"); do
        if [[ $(ps -o sid= -p "$run" | tr -d ' ') == "$run" ]]; then
            pkill -KILL --session "$run" || true
        else
            # The line above can have ended it already.
            kill -KILL "$run" || true
        fi
    done
} 2>/dev/null

# Use it with: trap cleanup EXIT
cleanup() {
    local status=$?
    set +e
    trap - ERR
    if (( status )); then
        echo '--- the last output' >&2
        tail -n 40 "$work/output" >&2
    fi
    [[ -z ${listener:-} ]] || kill "$listener" 2>/dev/null
    kill_update
    remove_all > /dev/null 2>&1
    exit "$status"
}
