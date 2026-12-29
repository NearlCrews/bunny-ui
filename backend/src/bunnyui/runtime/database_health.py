"""Schema readiness probe for the Compose health checks of the worker and the connectors.

It repeats every few seconds, so it must not import the whole application as the roles do.
"""

import json
import os
import sys
from pathlib import Path
from time import time

from bunnyui.runtime.config import Config
from bunnyui.storage.database import Database

PROGRESS_MAX_AGE_SECONDS = 90


def worker_progress_path() -> Path | None:
    value = os.environ.get("BUNNY_UI_WORKER_PROGRESS_PATH")
    return Path(value) if value else None


def progress_is_recent(path: Path) -> bool:
    try:
        return 0 <= time() - path.stat().st_mtime <= PROGRESS_MAX_AGE_SECONDS
    except OSError:
        return False


def main() -> int:
    try:
        progress = worker_progress_path()
        if progress is not None and not progress_is_recent(progress):
            return 1
        database = Database(Config.from_env(role="health").database_url)
        try:
            return 0 if database.schema_ready() else 1
        finally:
            database.dispose()
    except Exception:
        # Exception strings and tracebacks can contain SQL credentials.
        print(json.dumps({"event": "runtime_failed", "role": "health"}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
