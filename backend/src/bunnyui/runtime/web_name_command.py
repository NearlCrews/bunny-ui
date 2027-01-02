"""The command of the installer that gives the web page its name on the tailnet.

It says on stderr what the page would show, and prints only the address on stdout.
"""

import os
import sys
from collections.abc import Callable
from threading import Event, Thread
from time import monotonic
from uuid import uuid4

from bunnyui.api.errors import DETAILS
from bunnyui.domain.publications import PublicationError, publication_label
from bunnyui.domain.web_name import (
    ON_YOUR_PHONE,
    SIGN_IN_PERIOD,
    Step,
    WebName,
    WebNameError,
)
from bunnyui.services.web_name import WebNameService

LOOK_SECONDS = 1.0
# The publisher starts beside this command, so its silence means nothing at first.
START_SECONDS = 45.0
# The installer gives no advice after this one, because a person decided something else.
CHANGED_ELSEWHERE = 3


def tell(text: str) -> None:
    print(text, file=sys.stderr, flush=True)


def until_input_ends() -> Event:
    """Stop with the installer. Docker ends the input of a command that nobody follows any more."""
    ended, source = Event(), sys.stdin.fileno()

    def read() -> None:
        # Not through the buffer of `sys.stdin`, whose lock would stop Python at its end.
        while os.read(source, 1024):
            pass
        ended.set()

    Thread(target=read, daemon=True).start()
    return ended


def _words(shown: WebName) -> str:
    lines = [shown.title, *(text for text in shown.paragraphs if text != ON_YOUR_PHONE)]
    if shown.link is not None:
        lines.append(f"  {shown.link.url}")
    if shown.command is not None:
        lines.append(f"  {shown.command}")
    if shown.step is Step.APPROVE:
        lines.append("Waiting for your approval. BunnyUI keeps running if you press Ctrl+C.")
    return "\n".join(lines)


def join_tailnet(
    service: WebNameService,
    name: str | None,
    *,
    ended: Event | None = None,
    clock: Callable[[], float] = monotonic,
) -> int:
    """Start the sign-in, and wait until the address works or only a person can go on."""
    try:
        label = publication_label(name) if name else None
        return _join(service, label, ended or until_input_ends(), clock)
    except (WebNameError, PublicationError) as error:
        tell(DETAILS.get(error.code, "BunnyUI could not store the name."))
        return 1


def _join(
    service: WebNameService, name: str | None, ended: Event, clock: Callable[[], float]
) -> int:
    began, pressed, said = clock(), False, ""
    # The name that this command set or found. From then on, only the page changes it.
    settled: str | None = None
    while True:
        shown = service.at_computer()
        begins = shown.step in {Step.NEW, Step.AGAIN}
        gone = shown.step in {Step.NEW, Step.LEAVE}
        if settled is not None and (gone or shown.label != settled):
            tell("Somebody changed or removed this name meanwhile, so this command ends here.")
            return CHANGED_ELSEWHERE
        label = settled or name or shown.label
        if (begins and not pressed) or (label != shown.label and shown.step is not Step.LEAVE):
            try:
                shown = service.save_at_computer(shown.revision, label, begins, uuid4().hex)
            except WebNameError as error:
                if error.code != "revision_conflict":
                    raise
            else:
                pressed, settled = pressed or begins, label
            continue
        if shown.step is not Step.LEAVE:
            settled = label
        waited = clock() - began
        if shown.step is not Step.STOPPED or waited > START_SECONDS:
            words = _words(shown)
            if words != said:
                tell(words)
                said = words
            if shown.step is Step.READY:
                print(shown.address, flush=True)
                return 0
            if begins or shown.step in {Step.OFF, Step.STOPPED}:
                return 1
        if waited >= SIGN_IN_PERIOD.total_seconds():
            tell("This was not finished within 30 minutes.")
            return 1
        if ended.wait(LOOK_SECONDS):
            return 1
