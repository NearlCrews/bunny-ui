"""Validation for the radio names accepted by native management."""

import unicodedata


def valid_owner_name(name: str) -> bool:
    """The pinned Meshtastic firmware stores up to 24 UTF-8 bytes before its NUL terminator."""
    return _valid(name, 24)


def valid_meshcore_name(name: str) -> bool:
    """MeshCore 1.18 and 1.19 store up to 31 bytes, and cut a longer name without an error."""
    return _valid(name, 31)


def _valid(name: str, limit: int) -> bool:
    try:
        return (
            bool(name.strip())
            and len(name.encode("utf-8")) <= limit
            and not any(unicodedata.category(char) == "Cc" for char in name)
        )
    except UnicodeEncodeError:
        return False
