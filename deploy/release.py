"""Decide which release may become the stable one. The release workflow runs this file.

It needs only the Python of the runner, and it never contacts GitHub or a registry.
"""

import json
import re
import sys
import tomllib
from pathlib import Path
from typing import Any, cast

# The images for one processor add a suffix of up to 6 characters to the tag.
IMAGE_TAG = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,121}")
STABLE_TAG = re.compile(r"v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")
PROJECT = Path(__file__).resolve().parents[1] / "pyproject.toml"
VERSION_LABEL = "org.opencontainers.image.version"


class ReleaseError(Exception):
    """A release that the workflow must not continue."""


def stable_version(tag: str) -> tuple[int, ...] | None:
    """Return the numbers of an exact vX.Y.Z tag, or nothing for any other tag."""
    match = STABLE_TAG.fullmatch(tag)
    return tuple(int(number) for number in match.groups()) if match else None


def project_version() -> str:
    """Return the version that the program shows. A unit test compares its other copies with it."""
    return str(tomllib.loads(PROJECT.read_text())["project"]["version"])


def check_tag(tag: str, prerelease: bool, version: str) -> bool:
    """Say whether the release may become stable after it passed every check.

    Its tag must name the version of the program. Otherwise each installation with this release
    would offer the same release again.
    """
    if tag == "latest" or not IMAGE_TAG.fullmatch(tag):
        raise ReleaseError("Use a versioned release tag that is valid as a Docker tag.")
    if not prerelease:
        raise ReleaseError(
            "Mark this release as a prerelease, and run the workflow again. "
            "The workflow marks it as stable after it passed every check."
        )
    if stable_version(tag) is None:
        return False
    if tag != f"v{version}":
        raise ReleaseError(f"This commit is version {version}. Its tag must be v{version}.")
    return True


def _label(image: dict[str, Any]) -> str:
    labels = cast(dict[str, str] | None, image["config"].get("Labels"))
    return (labels or {}).get(VERSION_LABEL, "")


def image_version(description: str) -> str:
    """Read the release tag from the image that Docker Buildx describes as JSON.

    An image for several processors has one entry for each of them.
    """
    image = cast(dict[str, Any], json.loads(description))
    entries: list[dict[str, Any]] = [image] if "config" in image else list(image.values())
    versions = {_label(entry) for entry in entries}
    version = versions.pop() if len(versions) == 1 else ""
    if stable_version(version) is None:
        raise ReleaseError("Cannot read which release the latest tag has now.")
    return version


def may_promote(tag: str, present: list[str]) -> bool:
    """Say whether a tag is at least as new as every image that has the latest tag.

    The same version is allowed, so that a second run can finish what the first one began.
    """
    version = stable_version(tag)
    if version is None:
        raise ReleaseError("Only a release with a tag such as v1.2.3 can become stable.")
    return all(version >= cast(tuple[int, ...], stable_version(other)) for other in present)


def main(arguments: list[str]) -> None:
    match arguments:
        case ["check", tag, "true" | "false" as prerelease]:
            print(f"stable={str(check_tag(tag, prerelease == 'true', project_version())).lower()}")
        case ["compare", tag, *files] if files:
            present = [image_version(Path(name).read_text()) for name in files]
            print(f"promote={str(may_promote(tag, present)).lower()}")
        case _:
            raise ReleaseError("Usage: release.py check TAG true|false, or compare TAG FILE...")


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except ReleaseError as error:
        sys.exit(str(error))
