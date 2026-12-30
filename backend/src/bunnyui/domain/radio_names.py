"""Validation for the Meshtastic display name accepted by native management."""

import unicodedata


def valid_owner_name(name: str) -> bool:
    """The pinned firmware stores up to 24 UTF-8 bytes before its NUL terminator."""
    try:
        return (
            bool(name.strip())
            and len(name.encode("utf-8")) <= 24
            and not any(unicodedata.category(char) == "Cc" for char in name)
        )
    except UnicodeEncodeError:
        return False
