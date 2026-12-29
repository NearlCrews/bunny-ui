"""Configured-key interoperability through the established cipher library only."""

from bunnyui.domain.ingestion import ChannelKey
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.ciphers.aead import AESCCM


class ChannelDecodeError(ValueError):
    pass


def channel_hash(key: ChannelKey) -> int:
    """Pinned firmware's routing discriminator, not an identity or authentication check."""
    value = 0
    for byte in key.name.encode("utf-8") + key.key:
        value ^= byte
    return value ^ (0xAE if key.mode == "aes_ccm" else 0)


def decrypt_configured(
    ciphertext: bytes,
    *,
    sender: int,
    destination: int,
    packet_id: int,
    channel: str,
    hash_value: int,
    keys: tuple[ChannelKey, ...],
) -> tuple[bytes | None, str | None, str | None]:
    if len(keys) > 64:
        raise ChannelDecodeError("too_many_configured_keys")
    candidates: list[ChannelKey] = []
    for key in keys:
        if key.name != channel:
            continue
        if (
            len(key.key) not in {16, 32}
            or key.mode not in {"aes_ctr", "aes_ccm"}
            or len(key.id) > 120
        ):
            raise ChannelDecodeError("invalid_configured_key")
        if channel_hash(key) == hash_value:
            candidates.append(key)
    if len(candidates) > 1:
        raise ChannelDecodeError("ambiguous_configured_keys")
    if not candidates:
        return None, None, None
    key = candidates[0]
    plaintext = decrypt(
        key, ciphertext, sender=sender, destination=destination, packet_id=packet_id
    )
    return plaintext, key.id, key.mode


def decrypt(
    key: ChannelKey, ciphertext: bytes, *, sender: int, destination: int, packet_id: int
) -> bytes:
    """Decrypt with one chosen key. Only AES-CCM proves that the key was the right one."""
    nonce = packet_id.to_bytes(8, "little") + sender.to_bytes(4, "little") + bytes(4)
    try:
        if key.mode == "aes_ccm":
            aad = sender.to_bytes(4, "little") + destination.to_bytes(4, "little")
            return AESCCM(key.key, tag_length=12).decrypt(nonce[:13], ciphertext, aad)
        context = Cipher(algorithms.AES(key.key), modes.CTR(nonce)).decryptor()
        return context.update(ciphertext) + context.finalize()
    except (InvalidTag, ValueError) as error:
        raise ChannelDecodeError("channel_decoding_failed") from error
