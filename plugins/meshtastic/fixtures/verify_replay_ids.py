"""Verify authored replay-ID vectors by compiling the pinned upstream C++ function.

Supply a public PhoneAPI.cpp fetched from the immutable commit in the fixture.
This script never connects to a radio or compiles an unverified input file.
"""

import argparse
import hashlib
import json
import re
import subprocess
import tempfile
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path)
    source = parser.parse_args().source
    directory = Path(__file__).resolve().parent
    vector = json.loads((directory / "replay-ids.json").read_text())
    provenance = json.loads((directory.parent / "firmware-provenance.json").read_text())
    expected = next(
        row["sha256"] for row in provenance["files"] if row["path"] == "src/mesh/PhoneAPI.cpp"
    )
    data = source.read_bytes()
    if hashlib.sha256(data).hexdigest() != expected:
        raise SystemExit("Pinned public PhoneAPI source checksum mismatch")
    function = re.search(r"uint32_t makeReplayPacketId\(.*?\n}", data.decode(), re.DOTALL)
    if function is None:
        raise SystemExit("Pinned replay function was not found")
    kinds: list[int] = list(dict.fromkeys(vector["kinds"].values()))
    inputs = ",".join(f"{value}u" for value in kinds)
    program = (
        "#include <cstdint>\n#include <iostream>\nusing NodeNum=uint32_t;\n"
        + function[0]
        + "\nint main(){for(uint32_t kind : {"
        + inputs
        + "}) std::cout<<kind"
        + f'<<" "<<makeReplayPacketId({vector["sender"]}u,{vector["timestamp"]}u,kind)'
        + '<<"\\n";}\n'
    )
    with tempfile.TemporaryDirectory(prefix="bunny-ui-replay-evidence-") as temporary:
        root = Path(temporary)
        (root / "replay.cpp").write_text(program)
        subprocess.run(
            ["c++", "-std=c++17", str(root / "replay.cpp"), "-o", str(root / "replay")],
            check=True,
            capture_output=True,
            timeout=30,
        )
        result = subprocess.run(
            [str(root / "replay")], check=True, capture_output=True, text=True, timeout=5
        )
    actual = {
        int(kind): int(value)
        for kind, value in (line.split() for line in result.stdout.splitlines())
    }
    for name, kind in vector["kinds"].items():
        if actual[kind] != vector["ids"][name]:
            raise SystemExit("Replay-ID fixture differs from the compiled pinned function")
    print("Replay-ID vectors match the compiled pinned upstream function.")


if __name__ == "__main__":
    main()
