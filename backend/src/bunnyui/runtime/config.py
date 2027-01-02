"""Bootstrap configuration with private files and explicit transport policy."""

import base64
import ipaddress
import os
import re
import stat
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from bunnyui.domain.auth import digest
from bunnyui.domain.owner_management import TESTED_RADIOS, TestedRadios
from bunnyui.security.observation_fingerprints import HmacObservationFingerprinter
from bunnyui.storage.accounts import Account
from sqlalchemy.engine import URL

OWNER = "bunnyui"
# Every other role signs in as the owner of the schema, or states its account explicitly.
ROLE_ACCOUNTS = {
    "app": Account.APP,
    "recover": Account.APP,
    "web-name": Account.APP,
    "worker": Account.WORKER,
    "connectors": Account.CONNECTORS,
}


class ConfigError(ValueError):
    """Invalid bootstrap configuration, without sensitive values in the message."""


def read_secret_file(path: str | Path, *, maximum_bytes: int = 16384) -> str:
    """Read a private regular file without following a leaf symlink."""
    descriptor: int | None = None
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
        metadata = os.fstat(descriptor)
        if not stat.S_ISREG(metadata.st_mode) or stat.S_IMODE(metadata.st_mode) & 0o077:
            raise ConfigError("secret files must be private regular files")
        if not 0 < metadata.st_size <= maximum_bytes:
            raise ConfigError("secret file size is invalid")
        with os.fdopen(descriptor, "rb") as stream:
            descriptor = None
            raw = stream.read(maximum_bytes + 1)
        if len(raw) > maximum_bytes:
            raise ConfigError("secret file size is invalid")
        value = raw.decode("utf-8").rstrip("\r\n")
        if not value or any(character in value for character in "\x00\r\n"):
            raise ConfigError("secret file content is invalid")
        return value
    except (OSError, UnicodeError) as exc:
        raise ConfigError("secret file cannot be read") from exc
    finally:
        if descriptor is not None:
            os.close(descriptor)


def load_observation_fingerprinter(path: Path | None, key_id: str) -> HmacObservationFingerprinter:
    """Load the connector-only key. There is no generated, derived, or public fallback."""
    if path is None:
        raise ConfigError("observation fingerprint key file is required")
    try:
        return HmacObservationFingerprinter(
            base64.b64decode(read_secret_file(path, maximum_bytes=128), validate=True), key_id
        )
    except ValueError:
        raise ConfigError("observation fingerprint key configuration is invalid") from None


def database_user(value: str | None, role: str | None) -> str:
    """Return the database account of a process role, and refuse any other one for it."""
    account = ROLE_ACCOUNTS.get(role or "")
    user = value or (account.value if account is not None else OWNER)
    if account is not None and user != account.value:
        raise ConfigError("this process role has its own database account")
    return user


def account_passwords(values: Mapping[str, str]) -> dict[Account, str]:
    """Read the password of each process account, for the migration that sets them."""
    files = {
        account: values.get(f"BUNNY_UI_DATABASE_{account.name}_PASSWORD_FILE")
        for account in Account
    }
    passwords = {
        account: read_secret_file(path) for account, path in files.items() if path is not None
    }
    if set(passwords) != set(Account):
        raise ConfigError("migration requires a password file for each process database account")
    if len({*passwords.values()}) != len(passwords):
        raise ConfigError("process database accounts require different passwords")
    return passwords


def _port(value: str) -> int:
    try:
        port = int(value)
        if not 1 <= port <= 65535:
            raise ValueError
        return port
    except ValueError as exc:
        raise ConfigError("port must be between 1 and 65535") from exc


def trusted_proxies(value: str) -> tuple[str, ...]:
    """Validate the peers allowed to supply a forwarded client address. Empty trusts nobody."""
    if not value.strip():
        return ()
    entries = [entry.strip() for entry in value.split(",")]
    if len(entries) > 16:
        raise ConfigError("trusted proxies are limited to 16 entries")
    accepted: list[str] = []
    for entry in entries:
        try:
            network = ipaddress.ip_network(entry)
        except ValueError as exc:
            raise ConfigError("trusted proxies must be IP addresses or CIDR ranges") from exc
        # A zero-length prefix is a wildcard, and a scoped address names a local interface.
        if network.prefixlen == 0 or "%" in entry:
            raise ConfigError("trusted proxies must name specific addresses")
        accepted.append(str(network if "/" in entry else network.network_address))
    return tuple(accepted)


def bluetooth_reserved_addresses(value: str) -> tuple[str, ...]:
    """Validate explicit Bluetooth addresses reserved for host recovery. Empty allows none."""
    if not value:
        return ()
    entries = value.split(",")
    if len(entries) > 16:
        raise ConfigError("Bluetooth reserved addresses are limited to 16 entries")
    accepted: list[str] = []
    seen: set[str] = set()
    for entry in entries:
        if not entry:
            raise ConfigError("Bluetooth reserved addresses must not contain empty entries")
        if not re.fullmatch(r"(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}", entry):
            raise ConfigError("Bluetooth reserved addresses must be exact MAC addresses")
        normalized = entry.upper()
        if normalized in seen:
            raise ConfigError("Bluetooth reserved addresses must not contain duplicates")
        seen.add(normalized)
        accepted.append(normalized)
    return tuple(accepted)


def database_volume_path(value: str) -> Path | None:
    """Validate where the database volume is mounted for measuring free space. Empty is none.

    The path does not have to exist. An unavailable mount is reported as an unknown
    measurement, because it must not stop the worker.
    """
    if not value:
        return None
    path = Path(value)
    if not path.is_absolute() or ".." in path.parts or not value.isprintable():
        raise ConfigError("database volume path must be an absolute path")
    return path


def shown_line(value: str | None, limit: int = 1000) -> str | None:
    """Accept one line of text to show. This process never runs it.

    A folder can have a name that no page can show safely. That must not stop the app.
    """
    return value if value and len(value) <= limit and value.isprintable() else None


def device_root(value: str) -> Path | None:
    """Validate where the devices of the host are mounted. Empty allows no found port."""
    if not value:
        return None
    path = Path(value)
    # A saved address names a device below /dev, and so must the path that opens it.
    if path.parts[:2] != ("/", "dev") or ".." in path.parts or not value.isprintable():
        raise ConfigError("device root must be a path below /dev")
    return path


def interface_address(value: str) -> str | None:
    """Validate one address of this host that virtual nodes may listen on. Empty is none.

    A container uses the unspecified address, because its published ports decide who can
    reach it.
    """
    if not value:
        return None
    try:
        address = ipaddress.ip_address(value)
    except ValueError as exc:
        raise ConfigError("virtual node addresses must be IP addresses") from exc
    if address.is_multicast or "%" in value or value == "255.255.255.255":
        raise ConfigError("virtual node addresses must belong to this host")
    return str(address)


def published_endpoint(values: Mapping[str, str]) -> tuple[str, int] | None:
    """Return the host address and the one port where a container publishes virtual nodes.

    Only loopback or every address says nothing about what an app can use, so that is none.
    """
    host = interface_address(values.get("BUNNY_UI_VIRTUAL_NODE_HOST_ADDRESS", ""))
    if host is None:
        return None
    address = ipaddress.ip_address(host)
    if address.is_loopback or address.is_unspecified:
        return None
    return host, _port(values.get("BUNNY_UI_VIRTUAL_NODE_PORT", "4403"))


def validate_origin(value: str, allow_insecure_http: bool) -> tuple[str, bool]:
    try:
        parsed = urlsplit(value)
        if (
            not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path not in ("", "/")
            or parsed.query
            or parsed.fragment
            or any(character.isspace() for character in value)
            or "\\" in value
            or not re.fullmatch(r"[a-zA-Z0-9._:-]+", parsed.hostname)
            or (parsed.port is not None and not 1 <= parsed.port <= 65535)
        ):
            raise ConfigError("public origin must be an origin without credentials or a path")
        host = f"[{parsed.hostname}]" if ":" in parsed.hostname else parsed.hostname
        port = parsed.port
        authority = (
            host
            if port is None or (parsed.scheme, port) in {("https", 443), ("http", 80)}
            else f"{host}:{port}"
        )
        normalized = f"{parsed.scheme}://{authority}"
        if parsed.scheme == "https":
            return normalized, False
        try:
            loopback = (
                parsed.hostname == "localhost" or ipaddress.ip_address(parsed.hostname).is_loopback
            )
        except ValueError:
            loopback = False
        if parsed.scheme != "http" or not loopback or not allow_insecure_http:
            raise ConfigError("HTTPS is required unless loopback HTTP is explicitly enabled")
        return normalized, True
    except ValueError as exc:
        if isinstance(exc, ConfigError):
            raise
        raise ConfigError("public origin is invalid") from exc


@dataclass(frozen=True)
class Config:
    database_url: URL = field(repr=False)
    setup_digest: str = field(repr=False)
    account_passwords: Mapping[Account, str] | None = field(default=None, repr=False)
    public_origin: str = "https://localhost"
    allow_insecure_http: bool = False
    listen_host: str = "127.0.0.1"
    listen_port: int = 4180
    static_dir: Path | None = None
    fixture_mode: bool = True
    master_public_key_file: Path | None = None
    master_private_key_file: Path | None = field(default=None, repr=False)
    master_key_id: str = "master-v1"
    runtime_dir: Path | None = None
    # Shared with the publisher and no other process. Without it, there are no names on the tailnet.
    publisher_dir: Path | None = None
    # Shared with the publisher, which passes on browsers there. Only the app opens it.
    web_dir: Path | None = None
    # Shared with the finder and no other process. Without it, nobody looks for radios.
    finder_dir: Path | None = None
    # Where this process sees the devices of the host. It allows every USB serial port there.
    device_root: Path | None = None
    secret_fingerprint_key_file: Path | None = field(default=None, repr=False)
    observation_fingerprint_key_file: Path | None = field(default=None, repr=False)
    observation_fingerprint_key_id: str = "observation-v1"

    serial_devices: tuple[str, ...] = ()
    bluetooth_enabled: bool = False
    trusted_proxy_ips: tuple[str, ...] = ()
    # Only the published images name their release.
    local_build: bool = True
    # What updates this installation, as its installer wrote it. An administrator can copy it.
    update_command: str | None = None
    # The file on the host with the messages of an update, and the helper that starts one.
    update_log: str | None = None
    updater_dir: Path | None = None
    bluetooth_reserved_addresses: tuple[str, ...] = field(default=(), repr=False)
    database_volume_path: Path | None = None
    virtual_node_lan_address: str | None = None
    virtual_node_published: tuple[str, int] | None = None
    virtual_node_tailnet_address: str | None = None
    # Tests supply fictional combinations. An installation uses the tested ones it shipped with.
    tested_radios: TestedRadios = field(default_factory=lambda: TESTED_RADIOS, repr=False)

    @classmethod
    def from_env(
        cls,
        environ: Mapping[str, str] | None = None,
        *,
        role: str | None = None,
    ) -> Config:
        values = os.environ if environ is None else environ
        password_file = values.get("BUNNY_UI_DATABASE_PASSWORD_FILE")
        if not password_file:
            raise ConfigError("database password file is required")
        password = read_secret_file(password_file)
        host = values.get("BUNNY_UI_DATABASE_HOST", "127.0.0.1")
        name = values.get("BUNNY_UI_DATABASE_NAME", "bunnyui")
        user = database_user(values.get("BUNNY_UI_DATABASE_USER"), role)
        if not re.fullmatch(r"[a-zA-Z0-9_.:-]{1,253}", host):
            raise ConfigError("database host is invalid")
        if not all(re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]{0,62}", value) for value in (name, user)):
            raise ConfigError("database name or user is invalid")
        insecure = values.get("BUNNY_UI_ALLOW_INSECURE_HTTP", "false")
        if insecure not in {"true", "false"}:
            raise ConfigError("HTTP override must be true or false")
        origin, effective_insecure = validate_origin(
            values.get("BUNNY_UI_PUBLIC_ORIGIN", "https://localhost"), insecure == "true"
        )
        listen_host = values.get("BUNNY_UI_LISTEN_HOST", "127.0.0.1")
        try:
            ipaddress.ip_address(listen_host)
        except ValueError as exc:
            raise ConfigError("listen host must be an IP address") from exc
        setup_file = values.get("BUNNY_UI_SETUP_TOKEN_FILE")
        if role == "app" and not setup_file:
            raise ConfigError("setup token file is required for the app role")
        setup_digest = digest(read_secret_file(setup_file)) if setup_file else digest("")
        static_value = values.get("BUNNY_UI_STATIC_DIR")
        static_dir = Path(static_value).resolve() if static_value else None
        if static_dir is not None and not static_dir.is_dir():
            raise ConfigError("static application directory is unavailable")
        fixture_value = values.get("BUNNY_UI_FIXTURE_MODE", "false")
        if fixture_value not in {"true", "false"}:
            raise ConfigError("fixture mode must be true or false")
        serial_devices = tuple(filter(None, values.get("BUNNY_UI_SERIAL_DEVICES", "").split(",")))
        if len(serial_devices) > 16 or any(
            not value.startswith("/dev/")
            or ".." in value.split("/")
            or any(c.isspace() for c in value)
            for value in serial_devices
        ):
            raise ConfigError("serial device mapping is invalid")
        bluetooth = values.get("BUNNY_UI_BLUETOOTH_ENABLED", "false")
        if bluetooth not in {"true", "false"}:
            raise ConfigError("Bluetooth policy must be true or false")
        bluetooth_enabled = bluetooth == "true"
        reserved_bluetooth = bluetooth_reserved_addresses(
            values.get("BUNNY_UI_BLUETOOTH_RESERVED_ADDRESSES", "")
        )
        if reserved_bluetooth and not bluetooth_enabled:
            raise ConfigError("Bluetooth reserved addresses require Bluetooth to be enabled")
        observation_key = values.get("BUNNY_UI_OBSERVATION_FINGERPRINT_KEY_FILE")
        observation_key_id = values.get("BUNNY_UI_OBSERVATION_FINGERPRINT_KEY_ID", "observation-v1")
        if observation_key:
            if observation_key in {
                values.get("BUNNY_UI_MASTER_PRIVATE_KEY_FILE"),
                values.get("BUNNY_UI_SECRET_FINGERPRINT_KEY_FILE"),
            }:
                raise ConfigError("observation fingerprint key must be independent")
            load_observation_fingerprinter(Path(observation_key), observation_key_id)
        return cls(
            database_url=URL.create(
                "postgresql+psycopg",
                username=user,
                password=password,
                host=host,
                port=_port(values.get("BUNNY_UI_DATABASE_PORT", "5432")),
                database=name,
            ),
            setup_digest=setup_digest,
            account_passwords=account_passwords(values) if role == "migrate" else None,
            public_origin=origin,
            allow_insecure_http=effective_insecure,
            listen_host=listen_host,
            listen_port=_port(values.get("BUNNY_UI_LISTEN_PORT", "4180")),
            static_dir=static_dir,
            fixture_mode=fixture_value == "true",
            serial_devices=serial_devices,
            bluetooth_enabled=bluetooth_enabled,
            trusted_proxy_ips=trusted_proxies(values.get("BUNNY_UI_TRUSTED_PROXY_IPS", "")),
            bluetooth_reserved_addresses=reserved_bluetooth,
            local_build=not values.get("BUNNY_UI_RELEASE"),
            update_command=shown_line(values.get("BUNNY_UI_UPDATE_COMMAND", "")),
            update_log=shown_line(values.get("BUNNY_UI_UPDATE_LOG", "")),
            updater_dir=Path(values["BUNNY_UI_UPDATER_DIR"])
            if values.get("BUNNY_UI_UPDATER_DIR")
            else None,
            database_volume_path=database_volume_path(
                values.get("BUNNY_UI_DATABASE_VOLUME_PATH", "")
            ),
            virtual_node_lan_address=interface_address(
                values.get("BUNNY_UI_VIRTUAL_NODE_LAN_ADDRESS", "")
            ),
            virtual_node_published=published_endpoint(values),
            virtual_node_tailnet_address=interface_address(
                values.get("BUNNY_UI_VIRTUAL_NODE_TAILNET_ADDRESS", "")
            ),
            master_public_key_file=Path(values["BUNNY_UI_MASTER_PUBLIC_KEY_FILE"])
            if values.get("BUNNY_UI_MASTER_PUBLIC_KEY_FILE")
            else None,
            master_private_key_file=Path(values["BUNNY_UI_MASTER_PRIVATE_KEY_FILE"])
            if values.get("BUNNY_UI_MASTER_PRIVATE_KEY_FILE")
            else None,
            master_key_id=values.get("BUNNY_UI_MASTER_KEY_ID", "master-v1"),
            runtime_dir=Path(values["BUNNY_UI_RUNTIME_DIR"])
            if values.get("BUNNY_UI_RUNTIME_DIR")
            else None,
            publisher_dir=Path(values["BUNNY_UI_PUBLISHER_DIR"])
            if values.get("BUNNY_UI_PUBLISHER_DIR")
            else None,
            web_dir=Path(values["BUNNY_UI_WEB_DIR"]) if values.get("BUNNY_UI_WEB_DIR") else None,
            finder_dir=Path(values["BUNNY_UI_FINDER_DIR"])
            if values.get("BUNNY_UI_FINDER_DIR")
            else None,
            device_root=device_root(values.get("BUNNY_UI_DEVICE_ROOT", "")),
            secret_fingerprint_key_file=Path(values["BUNNY_UI_SECRET_FINGERPRINT_KEY_FILE"])
            if values.get("BUNNY_UI_SECRET_FINGERPRINT_KEY_FILE")
            else None,
            observation_fingerprint_key_file=Path(observation_key) if observation_key else None,
            observation_fingerprint_key_id=observation_key_id,
        )
