"""Reproduce the fictional packet fixture with an independent OpenSSL CLI invocation."""

import json
import subprocess
from pathlib import Path


def main() -> None:
    vector = json.loads((Path(__file__).parent / "openssl-ctr.json").read_text())
    nonce = (
        vector["packet_id"].to_bytes(8, "little")
        + vector["sender"].to_bytes(4, "little")
        + bytes(4)
    )
    if nonce.hex() != vector["nonce_hex"]:
        raise SystemExit("fixture nonce does not match the pinned wire layout")
    result = subprocess.run(
        [
            "openssl",
            "enc",
            "-aes-128-ctr",
            "-K",
            vector["key_hex"],
            "-iv",
            nonce.hex(),
        ],
        input=bytes.fromhex(vector["data_hex"]),
        capture_output=True,
        check=True,
    )
    if result.stdout.hex() != vector["ciphertext_hex"]:
        raise SystemExit("OpenSSL fixture ciphertext mismatch")
    print("Independent OpenSSL fictional packet fixture verified.")


if __name__ == "__main__":
    main()
