"""Checks of the choice of a stable release, without Docker or a network."""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any

from deploy.release import (
    VERSION_LABEL,
    ReleaseError,
    check_tag,
    image_version,
    main,
    may_promote,
    project_version,
    stable_version,
)


def image(version: str | None) -> dict[str, Any]:
    return {"config": {"Labels": {VERSION_LABEL: version} if version else None}}


class ReleaseTests(unittest.TestCase):
    def test_only_an_exact_version_can_become_stable(self) -> None:
        self.assertEqual(stable_version("v0.1.10"), (0, 1, 10))
        for tag in (
            "0.1.7",
            "v0.1",
            "v0.1.7-rc1",
            "v0.1.7-arm64",
            "v01.1.7",
            "v0.1.7\n",
            "v\u0660.1.7",
        ):
            self.assertIsNone(stable_version(tag), tag)

    def test_a_tag_must_be_a_docker_tag_with_room_for_the_processor(self) -> None:
        self.assertTrue(check_tag("v0.1.7", True, "0.1.7"))
        self.assertFalse(check_tag("v0.2.0-rc1", True, "0.2.0"))
        self.assertFalse(check_tag("v" * 122, True, "0.1.7"))
        for tag in ("latest", "", "v1/2", "-v1", "v" * 123, "v0.1.7\n"):
            with self.assertRaises(ReleaseError):
                check_tag(tag, True, "0.1.7")

    def test_a_release_that_people_already_see_is_refused(self) -> None:
        with self.assertRaisesRegex(ReleaseError, "as a prerelease"):
            check_tag("v0.1.7", False, "0.1.7")

    def test_a_stable_tag_names_the_version_of_the_program(self) -> None:
        for version in ("0.1.6", "0.1.70", "v0.1.7", ""):
            with self.assertRaisesRegex(ReleaseError, "Its tag must be"):
                check_tag("v0.1.7", True, version)
        self.assertIsNotNone(stable_version(f"v{project_version()}"))

    def test_the_present_release_comes_from_one_or_several_processors(self) -> None:
        self.assertEqual(image_version(json.dumps(image("v0.1.6"))), "v0.1.6")
        both = {"linux/amd64": image("v0.1.7"), "linux/arm64": image("v0.1.7")}
        self.assertEqual(image_version(json.dumps(both)), "v0.1.7")

    def test_an_unknown_present_release_stops_the_workflow(self) -> None:
        mixed = {"linux/amd64": image("v0.1.7"), "linux/arm64": image("v0.1.6")}
        for present in (mixed, image(None), image("main"), {}):
            with self.assertRaises(ReleaseError):
                image_version(json.dumps(present))

    def test_latest_never_goes_back(self) -> None:
        self.assertTrue(may_promote("v0.1.10", ["v0.1.9", "v0.1.9"]))
        self.assertTrue(may_promote("v1.0.0", ["v0.99.99", "v0.99.99"]))
        self.assertFalse(may_promote("v0.1.9", ["v0.1.10", "v0.1.10"]))
        self.assertFalse(may_promote("v0.1.9", ["v0.1.8", "v0.1.10"]))
        with self.assertRaises(ReleaseError):
            may_promote("v0.2.0-rc1", ["v0.1.9"])

    def test_a_second_run_can_finish_the_first(self) -> None:
        self.assertTrue(may_promote("v0.1.7", ["v0.1.7", "v0.1.6"]))

    def test_the_workflow_gets_its_outputs(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            present = Path(directory) / "app.json"
            present.write_text(json.dumps(image("v0.1.6")))
            for arguments, expected in (
                (["check", f"v{project_version()}", "true"], "stable=true\n"),
                (["check", "v0.2.0-rc1", "true"], "stable=false\n"),
                (["compare", "v0.1.7", str(present)], "promote=true\n"),
                (["compare", "v0.1.5", str(present)], "promote=false\n"),
            ):
                with redirect_stdout(io.StringIO()) as output:
                    main(arguments)
                self.assertEqual(output.getvalue(), expected)
        for arguments in ([], ["check", "v0.1.7"], ["check", "v0.1.7", ""], ["compare", "v0.1.7"]):
            with self.assertRaises(ReleaseError):
                main(arguments)


if __name__ == "__main__":
    unittest.main()
