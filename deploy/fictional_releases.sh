#!/usr/bin/env bash
# Make fictional releases of BunnyUI for the update tests: a Git repository and two images each.
# Nothing leaves this computer. Every release is the real source with one small change.
#
#   fictional_releases.sh DIRECTORY init SOURCE COMMIT REGISTRY APP_IMAGE PUBLISHER_IMAGE
#   fictional_releases.sh DIRECTORY release VERSION KIND
#   fictional_releases.sh DIRECTORY latest VERSION
#
# DIRECTORY/origin.git is the repository that an installation follows. `release` adds a commit to
# its main branch. If DIRECTORY/page.json exists, the page of these releases reads it instead of
# asking GitHub. Only `latest` offers the images, as the last step of the release workflow does.
set -euo pipefail

work=$(realpath -m -- "$1")
action=$2
shift 2
tree=$work/tree
export GIT_CONFIG_GLOBAL=/dev/null GIT_AUTHOR_NAME=Test GIT_AUTHOR_EMAIL=test@example.invalid
export GIT_COMMITTER_NAME=Test GIT_COMMITTER_EMAIL=test@example.invalid
setting() { cat -- "$work/$1"; }

copy_image() { # FROM TO
    docker buildx imagetools create --prefer-index=false --tag "$2" "$1" > /dev/null 2>&1
}

# Add a migration to the tree. Its statements come from standard input.
migration() { # NAME
    python3 - "$tree/backend" "$1" "$(cat)" <<'EOT'
import re, sys
from pathlib import Path

backend, name, statements = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
database = backend / "src/bunnyui/storage/database.py"
source = database.read_text()
head = re.search(r'^SCHEMA_REVISION = "(.*)"$', source, re.M).group(1)
database.write_text(source.replace(f'"{head}"', f'"{name}"', 1))
(backend / f"migrations/versions/{name}.py").write_text(
    f'from alembic import op\n\nrevision = "{name}"\ndown_revision = "{head}"\n'
    "branch_labels = None\ndepends_on = None\n\n\n"
    f"def upgrade() -> None:\n    op.execute({statements!r})\n"
)
EOT
}

# Put lines in front of the first line that matches, at its own indentation.
insert() { # FILE LINE TEXT
    python3 - "$tree/$1" "$2" "$3" <<'EOT'
import sys
from pathlib import Path

file, line, text = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
lines = file.read_text().split("\n")
place = next(number for number, item in enumerate(lines) if item.strip() == line)
indent = lines[place][: len(lines[place]) - len(lines[place].lstrip())]
lines[place:place] = [indent + item for item in text.split("\n")]
file.write_text("\n".join(lines))
EOT
}

in_role() { # ROLE STATEMENTS
    insert backend/src/bunnyui/runtime/cli.py 'services = compose(config, database)' \
        "if role == \"$1\":"$'\n'"    import time"$'\n'"    $2"
}

evidence() {
    sed -Ei 's/^EVIDENCE_VERSION = ([0-9]+)$/EVIDENCE_VERSION = \11/' \
        "$tree/backend/src/bunnyui/storage/evidence_tables.py"
}

# What a migration must never lose. A return has to bring it back.
# shellcheck disable=SC2016  # The dollar signs are SQL.
lose_data='DELETE FROM message_text; DELETE FROM message_input; DELETE FROM radio_command_text;
DELETE FROM auth_session; UPDATE channel_config SET secret_ciphertext = decode($$00$$, $$hex$$);'

# test_update.sh uses six of these kinds: good, app-crashes, evidence-fails, slow-good,
# connectors-crash, and plain-connectors-late. The others, and page.json, are for tests by hand in a
# virtual machine, where a power failure, a full disk, and systemd are real.
change() { # VERSION KIND
    local name=29990101_${1//[v.]/}
    app_commit='' publisher_commit='' base=false
    case "$2" in
        plain) base=true ;;
        good)
            base=true
            migration "$name" <<< "ALTER TABLE message_retention ADD COLUMN test_${1//[v.]/} integer NOT NULL DEFAULT 1; CREATE INDEX ON message_text (length(body));" ;;
        evidence) evidence ;;
        slow-migration) migration "$name" <<< "$lose_data SELECT pg_sleep(${SECONDS_OF_WORK:-150})" ;;
        slow-good) migration "$name" <<< "SELECT pg_sleep(${SECONDS_OF_WORK:-150})" ;;
        # The migration commits, and the work after it stops in the middle.
        evidence-fails)
            evidence
            migration "$name" <<< "$lose_data"
            insert backend/src/bunnyui/storage/evidence_rebuild.py 'ids = session.scalars(' \
                'if cursor: raise RuntimeError("fictional failure")' ;;
        app-hangs) migration "$name" <<< "$lose_data"; in_role app 'time.sleep(1e6)' ;;
        app-crashes) migration "$name" <<< "$lose_data"; in_role app 'raise SystemExit(7)' ;;
        plain-app-crashes) in_role app 'raise SystemExit(7)' ;;
        slow-app) in_role app "time.sleep(${SECONDS_OF_WORK:-150})" ;;
        connectors-crash) migration "$name" <<< 'SELECT 1'; in_role connectors 'raise SystemExit(7)' ;;
        plain-connectors-crash) in_role connectors 'raise SystemExit(7)' ;;
        # It works long enough to look healthy, again and again.
        plain-connectors-late) insert backend/src/bunnyui/runtime/cli.py 'services = compose(config, database)' \
            $'if role == "connectors":\n    import os, threading\n    threading.Timer('"${SECONDS_OF_WORK:-30}"$', os._exit, (7,)).start()' ;;
        worker-crashes) migration "$name" <<< 'SELECT 1'; in_role worker 'raise SystemExit(7)' ;;
        other-publisher) publisher_commit=$(printf '%040d' 7) ;;
        no-labels) app_commit=none publisher_commit=none ;;
        unknown-commit) app_commit=$(printf '%040d' 8) publisher_commit=$app_commit ;;
        # The new files cannot start anything, so the old ones have to return.
        bad-script) sed -i '2i exit 9' "$tree/deploy/compose.sh" ;;
        # These pass a check of the files, and fail when they start.
        bad-start) sed -i "/^command=/a [[ \$command != up ]] || exit 9" "$tree/deploy/compose.sh" ;;
        bad-compose) echo 'services: [' > "$tree/deploy/compose.install.yaml" ;;
        # Git needs room for each of these twice: in its own store, and as a file.
        big-files) for number in {1..20}; do head -c 100000 /dev/urandom > "$tree/deploy/fictional-$number"; done ;;
        # Compose makes the container of the database again.
        database-changes) sed -i '0,/^      POSTGRES_USER: bunnyui$/s//&\n      FICTIONAL: "1"/' "$tree/deploy/compose.yaml" ;;
        *) echo "Unknown kind $2" >&2; exit 2 ;;
    esac
}

build() { # IMAGE VERSION COMMIT
    local repository=$1 version=$2 commit=$3 labels=()
    [[ $commit == none ]] || labels=(--label "org.opencontainers.image.revision=$commit" --label "org.opencontainers.image.version=$version")
    local context=$work/context
    rm -rf -- "$context"
    mkdir "$context"
    if [[ $repository == bunny-ui ]]; then
        cp -R -- "$tree/backend/src" "$tree/backend/migrations" "$context"
        # The base image has labels of its own, and a label cannot be removed.
        printf 'FROM %s\nCOPY --chown=0:0 --chmod=a+rX src /app/backend/src\nCOPY --chown=0:0 --chmod=a+rX migrations /app/backend/migrations\n' \
            "$(setting app)" > "$context/Dockerfile"
        printf 'ENV BUNNY_UI_RELEASE=%s\n' "$version" >> "$context/Dockerfile"
    else
        printf 'FROM %s\n' "$(setting publisher)" > "$context/Dockerfile"
    fi
    if [[ $commit == none ]]; then
        printf 'LABEL org.opencontainers.image.revision="" org.opencontainers.image.version=""\n' >> "$context/Dockerfile"
    fi
    docker build --quiet --provenance=false "${labels[@]}" --tag "$(setting registry)/$repository:$version" "$context" > /dev/null
    docker push --quiet "$(setting registry)/$repository:$version" > /dev/null
}

case "$action" in
    init)
        mkdir -p -- "$work"
        git init --quiet --bare --initial-branch main "$work/origin.git"
        # An installation asks for the commit of a label by its number, as GitHub allows.
        git -C "$work/origin.git" config uploadpack.allowAnySHA1InWant true
        git -C "$1" push --quiet "$work/origin.git" "$2:refs/heads/main"
        git clone --quiet "$work/origin.git" "$tree"
        git -C "$tree" rev-parse HEAD > "$work/base"
        printf '%s\n' "$3" > "$work/registry"
        printf '%s\n' "$4" > "$work/app"
        printf '%s\n' "$5" > "$work/publisher"
        ;;
    release)
        git -C "$tree" rm -rq --cached . > /dev/null
        git -C "$tree" checkout --quiet --force "$(setting base)" -- .
        git -C "$tree" clean -fdq
        sed -i "s/^VERSION = .*/VERSION = \"${1#v}\"/" "$tree/backend/src/bunnyui/domain/version.py"
        if [[ -f $work/page.json ]]; then
            cp -- "$work/page.json" "$tree/backend/src/bunnyui/runtime/"
            # This is the one function that asks GitHub.
            cat >> "$tree/backend/src/bunnyui/runtime/github_releases.py" <<'EOT'


def get(url: str) -> HttpAnswer:
    from pathlib import Path

    return HttpAnswer(200, Path(__file__).with_name("page.json").read_bytes())


GitHubReleases.__init__.__defaults__ = (get,)
EOT
        fi
        change "$1" "$2"
        git -C "$tree" add --all
        git -C "$tree" commit --quiet --allow-empty --message "Release $1 ($2)"
        commit=$(git -C "$tree" rev-parse HEAD)
        build bunny-ui "$1" "${app_commit:-$commit}"
        build bunny-ui-publisher "$1" "${publisher_commit:-$commit}"
        git -C "$tree" push --quiet origin HEAD:main
        # Later releases contain the good ones, and never the broken ones.
        if [[ $base == true ]]; then printf '%s\n' "$commit" > "$work/base"; fi
        printf '%s %s %s\n' "$1" "$2" "$commit" | tee -a "$work/releases"
        ;;
    latest)
        copy_image "$(setting registry)/bunny-ui:$1" "$(setting registry)/bunny-ui:latest"
        copy_image "$(setting registry)/bunny-ui-publisher:$1" "$(setting registry)/bunny-ui-publisher:latest"
        ;;
    *) sed -n 2,12p "$0"; exit 2 ;;
esac
