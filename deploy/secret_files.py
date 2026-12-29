"""Create private files shared by the fixture harness and Compose installer."""

import base64
import os
import secrets
import sys
import tempfile
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

ACCOUNT_PASSWORDS = (
    "database_app_password",
    "database_worker_password",
    "database_connectors_password",
)


def provision_account_passwords(secret_dir: Path) -> None:
    """Supply any separate database account passwords an older fixture lacks."""
    secret_dir.mkdir(mode=0o700, exist_ok=True)
    for name in ACCOUNT_PASSWORDS:
        try:
            descriptor = os.open(
                secret_dir / name, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600
            )
        except FileExistsError:
            continue
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(secrets.token_urlsafe(32) + "\n")


def initialize_secrets(secret_dir: Path) -> None:
    secret_dir.mkdir(mode=0o700)
    provision_account_passwords(secret_dir)
    for name in ("database_password", "setup_token"):
        (secret_dir / name).write_text(secrets.token_urlsafe(32) + "\n")
    # The app retry key and connector observation key are independent.
    master = X25519PrivateKey.generate()
    for name, raw in (
        ("fingerprint_key", secrets.token_bytes(32)),
        ("observation_fingerprint_key", secrets.token_bytes(32)),
        ("master_public_key", master.public_key().public_bytes_raw()),
        ("master_private_key", master.private_bytes_raw()),
    ):
        (secret_dir / name).write_text(base64.b64encode(raw).decode("ascii") + "\n")


def prepare_installation(state: Path, fixture_mode: str) -> None:
    destination = state / "secrets"
    with tempfile.TemporaryDirectory(dir=state) as temporary:
        prepared = Path(temporary) / "secrets"
        initialize_secrets(prepared)
        (prepared / "fixture_mode").write_text(fixture_mode + "\n")
        prepared.rename(destination)


if __name__ == "__main__":
    os.umask(0o077)
    prepare_installation(Path(sys.argv[1]), sys.argv[2])
