"""Private bootstrap and origin policy, without any external connection."""

import base64
from pathlib import Path

import pytest
from bunnyui.domain.auth import digest
from bunnyui.runtime.composition import compose
from bunnyui.runtime.config import (
    Config,
    ConfigError,
    bluetooth_reserved_addresses,
    interface_address,
    load_observation_fingerprinter,
    read_secret_file,
    trusted_proxies,
    validate_origin,
)
from bunnyui.storage.database import Database
from sqlalchemy.engine import URL


def private_file(path: Path, content: str) -> Path:
    path.write_text(content)
    path.chmod(0o600)
    return path


def test_safe_url_and_setup_digest_never_appear_in_config_repr(tmp_path: Path) -> None:
    password = "fixture:@database/password?secret"
    token = "fixture-bootstrap-token"
    config = Config.from_env(
        {
            "BUNNY_UI_DATABASE_PASSWORD_FILE": str(private_file(tmp_path / "db", password)),
            "BUNNY_UI_SETUP_TOKEN_FILE": str(private_file(tmp_path / "setup", token)),
            "BUNNY_UI_PUBLIC_ORIGIN": "https://hop.example.test",
        },
        role="app",
    )
    assert config.database_url.password == password
    assert config.setup_digest == digest(token)
    assert password not in repr(config) and token not in repr(config)
    assert password not in str(config.database_url)
    assert config.listen_host == "127.0.0.1"


@pytest.mark.parametrize(
    "origin",
    [
        "http://127.0.0.1:4180",
        "http://localhost:4180",
        "http://[::1]:4180/",
    ],
)
def test_http_requires_explicit_loopback_override(origin: str) -> None:
    with pytest.raises(ConfigError):
        validate_origin(origin, False)
    normalized, insecure = validate_origin(origin, True)
    assert normalized == origin.rstrip("/") and insecure
    assert validate_origin("https://hop.example.test", True)[1] is False
    assert validate_origin("HTTPS://Hop.EXAMPLE.test:443/", False) == (
        "https://hop.example.test",
        False,
    )


@pytest.mark.parametrize(
    "origin",
    [
        "http://192.0.2.10:4180",
        "http://example.test",
        "https://user:secret@example.test",
        "https://example.test/path",
        "https://example.test?secret=value",
        "https://example.test#private",
        "https://example.test:0",
        "https://example.test:99999",
        "https://",
        "https://example.test\n",
        "https://example.test\\untrusted",
    ],
)
def test_origin_rejects_credentials_nonloopback_http_and_extra_components(origin: str) -> None:
    with pytest.raises(ConfigError):
        validate_origin(origin, True)


def test_secret_files_reject_public_modes_symlinks_and_unbounded_content(tmp_path: Path) -> None:
    path = private_file(tmp_path / "private", "fixture-secret\n")
    assert read_secret_file(path) == "fixture-secret"
    link = tmp_path / "link"
    link.symlink_to(path)
    with pytest.raises(ConfigError):
        read_secret_file(link)
    path.chmod(0o644)
    with pytest.raises(ConfigError):
        read_secret_file(path)
    path.chmod(0o600)
    for content in ["", "a\nb", "a\x00b", "x" * 20]:
        path.write_text(content)
        with pytest.raises(ConfigError):
            read_secret_file(path, maximum_bytes=16)
    with pytest.raises(ConfigError):
        read_secret_file(tmp_path)


def test_invalid_ports_missing_setup_and_unavailable_static_files(tmp_path: Path) -> None:
    values = {"BUNNY_UI_DATABASE_PASSWORD_FILE": str(private_file(tmp_path / "db", "fixture"))}
    with pytest.raises(ConfigError):
        Config.from_env(values, role="app")
    for field, value in [
        ("BUNNY_UI_DATABASE_PORT", "0"),
        ("BUNNY_UI_LISTEN_PORT", "70000"),
        ("BUNNY_UI_LISTEN_HOST", "untrusted.example.test"),
        ("BUNNY_UI_ALLOW_INSECURE_HTTP", "yes"),
        ("BUNNY_UI_DATABASE_NAME", "db;invalid"),
        ("BUNNY_UI_DATABASE_HOST", "https://db.invalid"),
        ("BUNNY_UI_STATIC_DIR", str(tmp_path / "absent")),
    ]:
        with pytest.raises(ConfigError):
            Config.from_env({**values, field: value})


def test_trusted_proxies_are_an_explicit_opt_in(tmp_path: Path) -> None:
    values = {"BUNNY_UI_DATABASE_PASSWORD_FILE": str(private_file(tmp_path / "db", "fixture"))}
    assert Config.from_env(values).trusted_proxy_ips == ()
    for blank in ("", "  "):
        config = Config.from_env({**values, "BUNNY_UI_TRUSTED_PROXY_IPS": blank})
        assert config.trusted_proxy_ips == ()
    configured = Config.from_env(
        {
            **values,
            "BUNNY_UI_TRUSTED_PROXY_IPS": "192.0.2.10, 198.51.100.0/24,2001:DB8::1,fd00::/64",
        }
    )
    assert configured.trusted_proxy_ips == (
        "192.0.2.10",
        "198.51.100.0/24",
        "2001:db8::1",
        "fd00::/64",
    )


@pytest.mark.parametrize(
    "value",
    [
        "*",
        "192.0.2.10,*",
        "0.0.0.0/0",
        "::/0",
        "proxy.example.test",
        "http://192.0.2.10",
        "192.0.2.300",
        "192.0.2.10/24",
        "192.0.2.10,,198.51.100.1",
        "fe80::1%eth0",
        ",".join(["192.0.2.10"] * 17),
    ],
)
def test_trusted_proxies_reject_wildcards_names_and_ambiguous_ranges(value: str) -> None:
    with pytest.raises(ConfigError, match=r"^trusted proxies ") as failed:
        trusted_proxies(value)
    assert value not in str(failed.value)


def test_fingerprint_key_configuration_is_optional_private_and_independent(tmp_path: Path) -> None:
    values = {"BUNNY_UI_DATABASE_PASSWORD_FILE": str(private_file(tmp_path / "db", "fixture"))}
    assert Config.from_env(values).secret_fingerprint_key_file is None
    fingerprint = private_file(
        tmp_path / "fingerprint", base64.b64encode(bytes(range(32))).decode()
    )
    config = Config.from_env({**values, "BUNNY_UI_SECRET_FINGERPRINT_KEY_FILE": str(fingerprint)})
    assert config.secret_fingerprint_key_file == fingerprint
    database = Database(URL.create("postgresql+psycopg", host="127.0.0.1"))
    try:
        assert compose(config, database).config is config
    finally:
        database.dispose()


def test_the_release_and_the_update_command_come_from_the_installer(tmp_path: Path) -> None:
    values = {"BUNNY_UI_DATABASE_PASSWORD_FILE": str(private_file(tmp_path / "db", "fixture"))}
    config = Config.from_env(values)
    assert config.local_build and config.update_command is None
    command = "cd /home/fictional/Große\\ Insel && ./deploy/compose.sh update"
    config = Config.from_env(
        {**values, "BUNNY_UI_RELEASE": "v0.1.7", "BUNNY_UI_UPDATE_COMMAND": command}
    )
    assert not config.local_build and config.update_command == command
    assert config.updater_dir is None and config.update_log is None
    button = {"BUNNY_UI_UPDATER_DIR": "/run/fictional", "BUNNY_UI_UPDATE_LOG": "/home/x/update.log"}
    config = Config.from_env({**values, **button})
    assert (config.updater_dir, config.update_log) == (Path("/run/fictional"), "/home/x/update.log")
    config = Config.from_env({**values, "BUNNY_UI_UPDATE_COMMAND": "x" * 1000})
    assert config.update_command == "x" * 1000
    # A folder can have such a name. The app starts, and shows no command.
    for hidden in ("", "a\u3000b", "a\u00a0b", "\u200d", "one\ntwo", "\x1b[31m", "x" * 1001):
        config = Config.from_env(
            {**values, "BUNNY_UI_UPDATE_COMMAND": hidden, "BUNNY_UI_UPDATE_LOG": hidden}
        )
        assert config.update_command is None and config.update_log is None


def observation_values(tmp_path: Path, contents: str) -> dict[str, str]:
    return {
        "BUNNY_UI_DATABASE_PASSWORD_FILE": str(private_file(tmp_path / "db", "fixture")),
        "BUNNY_UI_OBSERVATION_FINGERPRINT_KEY_FILE": str(
            private_file(tmp_path / "observation", contents)
        ),
    }


def test_observation_key_is_private_explicitly_identified_and_never_defaulted(
    tmp_path: Path,
) -> None:
    contents = base64.b64encode(bytes(range(32))).decode()
    values = observation_values(tmp_path, contents)
    config = Config.from_env({**values, "BUNNY_UI_OBSERVATION_FINGERPRINT_KEY_ID": "fictional-v2"})
    assert config.observation_fingerprint_key_file == tmp_path / "observation"
    assert config.observation_fingerprint_key_id == "fictional-v2"
    assert contents not in repr(config) and str(tmp_path / "observation") not in repr(config)
    fingerprinter = load_observation_fingerprinter(
        config.observation_fingerprint_key_file, config.observation_fingerprint_key_id
    )
    assert fingerprinter.kind.endswith(":fictional-v2")

    # Roles without the mount still start, but nothing can build a collector.
    del values["BUNNY_UI_OBSERVATION_FINGERPRINT_KEY_FILE"]
    absent = Config.from_env(values)
    assert absent.observation_fingerprint_key_file is None
    with pytest.raises(ConfigError, match=r"^observation fingerprint key file is required$"):
        load_observation_fingerprinter(
            absent.observation_fingerprint_key_file, absent.observation_fingerprint_key_id
        )


@pytest.mark.parametrize(
    ("contents", "key_id"),
    [
        ("not-valid-base64!", "fictional-v1"),
        (base64.b64encode(b"short").decode(), "fictional-v1"),
        (base64.b64encode(b"x" * 33).decode(), "fictional-v1"),
        (base64.b64encode(b"x" * 32).decode(), ""),
        *(
            (base64.b64encode(b"x" * 32).decode(), key_id)
            for key_id in ("Invalid ID", "Uppercase", "a:b", "-start", "end-", "x" * 65)
        ),
    ],
)
def test_bad_observation_key_configuration_fails_without_exposing_contents(
    tmp_path: Path, contents: str, key_id: str
) -> None:
    values = observation_values(tmp_path, contents)
    with pytest.raises(
        ConfigError, match=r"^observation fingerprint key configuration is invalid$"
    ) as failed:
        Config.from_env({**values, "BUNNY_UI_OBSERVATION_FINGERPRINT_KEY_ID": key_id})
    assert contents not in str(failed.value)


def test_observation_key_rejects_public_modes_and_reused_key_files(tmp_path: Path) -> None:
    values = observation_values(tmp_path, base64.b64encode(b"x" * 32).decode())
    key = values["BUNNY_UI_OBSERVATION_FINGERPRINT_KEY_FILE"]
    for other in ("BUNNY_UI_MASTER_PRIVATE_KEY_FILE", "BUNNY_UI_SECRET_FINGERPRINT_KEY_FILE"):
        with pytest.raises(ConfigError, match=r"^observation fingerprint key must be independent$"):
            Config.from_env({**values, other: key})
    Path(key).chmod(0o644)
    with pytest.raises(ConfigError):
        Config.from_env(values)


@pytest.mark.parametrize(
    "contents",
    [
        "not-valid-base64!",
        base64.b64encode(b"short").decode(),
        base64.b64encode(b"x" * 33).decode(),
    ],
)
def test_bad_fingerprint_key_file_fails_composition_without_exposing_contents(
    tmp_path: Path, contents: str
) -> None:
    key = private_file(tmp_path / "fingerprint", contents)
    database = Database(URL.create("postgresql+psycopg", host="127.0.0.1"))
    try:
        config = Config(database.engine.url, "fixture", secret_fingerprint_key_file=key)
        with pytest.raises(
            ConfigError, match=r"^secret fingerprint key file is invalid$"
        ) as failed:
            compose(config, database)
        assert contents not in str(failed.value)
        key.chmod(0o644)
        with pytest.raises(ConfigError, match=r"^secret fingerprint key file is invalid$"):
            compose(config, database)
    finally:
        database.dispose()


def test_bluetooth_reserved_addresses_default_empty_normalize_and_hide_from_repr(
    tmp_path: Path,
) -> None:
    values = {"BUNNY_UI_DATABASE_PASSWORD_FILE": str(private_file(tmp_path / "db", "fixture"))}
    assert Config(URL.create("postgresql+psycopg"), "fixture").bluetooth_reserved_addresses == ()
    assert Config.from_env(values).bluetooth_reserved_addresses == ()
    for enabled in ("false", "true"):
        config = Config.from_env(
            {
                **values,
                "BUNNY_UI_BLUETOOTH_ENABLED": enabled,
                "BUNNY_UI_BLUETOOTH_RESERVED_ADDRESSES": "",
            }
        )
        assert config.bluetooth_reserved_addresses == ()
    mixed = "aa:bb:cc:dd:ee:01,02:00:00:00:00:Ff"
    configured = Config.from_env(
        {
            **values,
            "BUNNY_UI_BLUETOOTH_ENABLED": "true",
            "BUNNY_UI_BLUETOOTH_RESERVED_ADDRESSES": mixed,
        }
    )
    assert configured.bluetooth_reserved_addresses == (
        "AA:BB:CC:DD:EE:01",
        "02:00:00:00:00:FF",
    )
    assert "AA:BB:CC:DD:EE:01" not in repr(configured)
    assert "aa:bb:cc:dd:ee:01" not in repr(configured)
    assert "02:00:00:00:00:FF" not in repr(configured)

    maximum = ",".join(f"02:00:00:00:00:{index:02x}" for index in range(16))
    at_limit = Config.from_env(
        {
            **values,
            "BUNNY_UI_BLUETOOTH_ENABLED": "true",
            "BUNNY_UI_BLUETOOTH_RESERVED_ADDRESSES": maximum,
        }
    )
    assert len(at_limit.bluetooth_reserved_addresses) == 16
    assert at_limit.bluetooth_reserved_addresses[0] == "02:00:00:00:00:00"
    assert at_limit.bluetooth_reserved_addresses[-1] == "02:00:00:00:00:0F"


@pytest.mark.parametrize(
    "value",
    [
        "*",
        "02:00:00:00:00:01,*",
        "02:00:00:*:00:01",
        "not-a-mac",
        "02-00-00-00-00-01",
        "020000000001",
        "02:00:00:00:00",
        "02:00:00:00:00:01:02",
        "GG:00:00:00:00:01",
        " 02:00:00:00:00:01",
        "02:00:00:00:00:01 ",
        "02:00:00:00:00:01\n",
        "02:00:00:00:00:01, 02:00:00:00:00:02",
        " ",
        ",",
        "02:00:00:00:00:01,",
        ",02:00:00:00:00:01",
        "02:00:00:00:00:01,,02:00:00:00:00:02",
        "aa:bb:cc:dd:ee:01,AA:BB:CC:DD:EE:01",
        ",".join(f"02:00:00:00:00:{index:02x}" for index in range(17)),
    ],
)
def test_bluetooth_reserved_addresses_reject_invalid_entries_without_leaking_input(
    tmp_path: Path, value: str
) -> None:
    values = {
        "BUNNY_UI_DATABASE_PASSWORD_FILE": str(private_file(tmp_path / "db", "fixture")),
        "BUNNY_UI_BLUETOOTH_ENABLED": "true",
        "BUNNY_UI_BLUETOOTH_RESERVED_ADDRESSES": value,
    }
    with pytest.raises(ConfigError, match=r"^Bluetooth reserved addresses ") as failed:
        bluetooth_reserved_addresses(value)
    for sensitive in ("02:00:00:00:00:01", "aa:bb:cc:dd:ee:01", "not-a-mac", "*"):
        assert sensitive not in str(failed.value).lower()
    with pytest.raises(ConfigError, match=r"^Bluetooth reserved addresses ") as env_failed:
        Config.from_env(values)
    for sensitive in ("02:00:00:00:00:01", "aa:bb:cc:dd:ee:01", "not-a-mac", "*"):
        assert sensitive not in str(env_failed.value).lower()


@pytest.mark.parametrize("enabled", [None, "false"])
def test_bluetooth_reserved_addresses_require_bluetooth_enabled(
    tmp_path: Path, enabled: str | None
) -> None:
    values = {
        "BUNNY_UI_DATABASE_PASSWORD_FILE": str(private_file(tmp_path / "db", "fixture")),
        "BUNNY_UI_BLUETOOTH_RESERVED_ADDRESSES": "02:00:00:00:00:01",
    }
    if enabled is not None:
        values["BUNNY_UI_BLUETOOTH_ENABLED"] = enabled
    with pytest.raises(ConfigError, match=r"^Bluetooth reserved addresses ") as failed:
        Config.from_env(values)
    assert "02:00:00:00:00:01" not in str(failed.value)


def test_virtual_nodes_listen_only_where_the_host_configuration_says(tmp_path: Path) -> None:
    values = {
        "BUNNY_UI_DATABASE_PASSWORD_FILE": str(private_file(tmp_path / "db", "fixture")),
        "BUNNY_UI_PUBLIC_ORIGIN": "https://hop.example.test",
    }
    closed = Config.from_env(values)
    assert (closed.virtual_node_lan_address, closed.virtual_node_tailnet_address) == (None, None)
    lan, tailnet = "BUNNY_UI_VIRTUAL_NODE_LAN_ADDRESS", "BUNNY_UI_VIRTUAL_NODE_TAILNET_ADDRESS"
    opened = Config.from_env({**values, lan: "192.0.2.10", tailnet: "2001:db8::1"})
    assert opened.virtual_node_lan_address == "192.0.2.10"
    assert opened.virtual_node_tailnet_address == "2001:db8::1"
    with pytest.raises(ConfigError, match="must be IP addresses"):
        Config.from_env({**values, lan: "bunny.example.test"})
    # The installer names the address and the port outside the container.
    host, port = "BUNNY_UI_VIRTUAL_NODE_HOST_ADDRESS", "BUNNY_UI_VIRTUAL_NODE_PORT"
    for unknown in ("", "127.0.0.1", "0.0.0.0"):
        assert Config.from_env({**values, host: unknown}).virtual_node_published is None
    published = {**values, host: "192.0.2.10"}
    assert Config.from_env(published).virtual_node_published == ("192.0.2.10", 4403)
    assert Config.from_env({**published, port: "4405"}).virtual_node_published == (
        "192.0.2.10",
        4405,
    )
    with pytest.raises(ConfigError, match="port must be between"):
        Config.from_env({**published, port: "phone"})


@pytest.mark.parametrize("value", ["224.0.0.1", "ff02::1", "fe80::1%eth0", "255.255.255.255"])
def test_an_address_of_no_single_host_is_refused(value: str) -> None:
    with pytest.raises(ConfigError, match="must belong to this host"):
        interface_address(value)


@pytest.mark.parametrize(
    ("role", "account"),
    [
        ("app", "bunnyui_app"),
        ("recover", "bunnyui_app"),
        ("worker", "bunnyui_worker"),
        ("connectors", "bunnyui_connectors"),
    ],
)
def test_each_process_uses_only_its_own_database_account(
    tmp_path: Path, role: str, account: str
) -> None:
    values = {
        "BUNNY_UI_DATABASE_PASSWORD_FILE": str(private_file(tmp_path / "db", "fixture")),
        "BUNNY_UI_SETUP_TOKEN_FILE": str(private_file(tmp_path / "setup", "fixture-token")),
    }
    assert Config.from_env(values, role=role).database_url.username == account
    values["BUNNY_UI_DATABASE_USER"] = account
    assert Config.from_env(values, role=role).database_url.username == account
    for other in {"bunnyui", "bunnyui_app", "bunnyui_worker", "bunnyui_connectors"} - {account}:
        with pytest.raises(ConfigError, match="its own database account"):
            Config.from_env({**values, "BUNNY_UI_DATABASE_USER": other}, role=role)


def test_migration_requires_a_different_password_for_each_process(tmp_path: Path) -> None:
    values = {"BUNNY_UI_DATABASE_PASSWORD_FILE": str(private_file(tmp_path / "db", "fixture"))}
    names = [f"BUNNY_UI_DATABASE_{name}_PASSWORD_FILE" for name in ("APP", "WORKER", "CONNECTORS")]
    for index, name in enumerate(names):
        with pytest.raises(ConfigError, match="password file for each"):
            Config.from_env(values, role="migrate")
        values[name] = str(private_file(tmp_path / name, f"fixture-secret-{index}"))
    config = Config.from_env(values, role="migrate")
    assert config.database_url.username == "bunnyui"
    assert config.account_passwords is not None and len(config.account_passwords) == 3
    assert "fixture-secret" not in repr(config)
    # No other role reads these files, even when its environment names them.
    assert Config.from_env(values, role="worker").account_passwords is None
    private_file(tmp_path / names[0], "fixture-secret-1")
    with pytest.raises(ConfigError, match="different passwords"):
        Config.from_env(values, role="migrate")
