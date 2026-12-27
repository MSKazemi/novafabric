"""``nova server`` admin commands change the registry the server reads.

The server takes ``db_path`` from its config. The commands ignored it, so
``revoke-role --config`` searched the default registry while the server went on
listing the role, and a stale default row even read as revoked.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from novafabric.cli.main import app
from novafabric.registry.store import get_db_path
from novafabric.server import api_keys, rbac_store
from novafabric.server import config as server_config

runner = CliRunner()


@pytest.fixture(autouse=True)
def _own_default_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    default = tmp_path / "default-server.yaml"
    monkeypatch.setattr(server_config, "_DEFAULT_CONFIG_PATH", default)
    monkeypatch.delenv("NOVAFABRIC_SERVER_DB_PATH", raising=False)
    return default


def _config(tmp_path: Path, db: Path) -> Path:
    path = tmp_path / "server.yaml"
    path.write_text(f"db_path: {db}\n")
    return path


def _server(*args: object) -> Result:
    return runner.invoke(app, ["server", *map(str, args)])


def test_revoke_role_uses_the_configs_db_path(tmp_path: Path) -> None:
    served = tmp_path / "srv.db"
    rbac_store.assign_role("alice@example.com", "writer", "t", db_path=served)
    rbac_store.assign_role("alice@example.com", "writer", "t")  # a stale default row
    result = _server(
        "revoke-role", "alice@example.com", "writer", "--config", _config(tmp_path, served)
    )
    assert result.exit_code == 0, result.output
    assert rbac_store.get_roles("alice@example.com", db_path=served) == []
    assert rbac_store.get_roles("alice@example.com") == ["writer"]


def test_assign_role_uses_the_configs_db_path(tmp_path: Path) -> None:
    served = tmp_path / "srv.db"
    result = _server(
        "assign-role", "alice@example.com", "writer", "--config", _config(tmp_path, served)
    )
    assert result.exit_code == 0, result.output
    assert rbac_store.get_roles("alice@example.com", db_path=served) == ["writer"]
    assert rbac_store.get_roles("alice@example.com") == []


@pytest.mark.parametrize("source", ["default config", "environment"])
def test_the_server_settings_count_without_config(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    _own_default_config: Path,
    source: str,
) -> None:
    served = tmp_path / "srv.db"
    if source == "environment":
        monkeypatch.setenv("NOVAFABRIC_SERVER_DB_PATH", str(served))
    else:
        _own_default_config.write_text(f"db_path: {served}\n")
    result = _server("assign-role", "alice@example.com", "writer")
    assert result.exit_code == 0, result.output
    assert rbac_store.get_roles("alice@example.com", db_path=served) == ["writer"]


def test_db_path_wins_over_the_config(tmp_path: Path) -> None:
    named = tmp_path / "named.db"
    conf = _config(tmp_path, tmp_path / "srv.db")
    result = _server(
        "assign-role", "alice@example.com", "writer", "--db-path", named, "--config", conf
    )
    assert result.exit_code == 0, result.output
    assert rbac_store.get_roles("alice@example.com", db_path=named) == ["writer"]
    assert not (tmp_path / "srv.db").exists()


def test_without_a_config_the_default_registry_is_used() -> None:
    result = _server("assign-role", "alice@example.com", "writer")
    assert result.exit_code == 0, result.output
    assert rbac_store.get_roles("alice@example.com") == ["writer"]


def test_the_api_key_commands_use_the_configs_db_path(tmp_path: Path) -> None:
    served = tmp_path / "srv.db"
    conf = _config(tmp_path, served)

    created = _server("api-key", "create", "--owner", "alice", "--config", conf)
    assert created.exit_code == 0, created.output
    (key,) = api_keys.list_keys(db_path=served)
    assert api_keys.list_keys() == []

    listed = _server("api-key", "list", "--json", "--config", conf)
    assert [row["key_id"] for row in json.loads(listed.stdout)] == [key["key_id"]]

    rotated = _server("api-key", "rotate", key["key_id"], "--config", conf)
    assert rotated.exit_code == 0, rotated.output
    revoked = _server("api-key", "revoke", key["key_id"], "--config", conf)
    assert revoked.exit_code == 0, revoked.output
    assert len(api_keys.list_keys(db_path=served)) == 2


@pytest.mark.parametrize(
    "args",
    [
        ("revoke-role", "alice@example.com", "writer"),
        ("list-scim-events",),
        ("api-key", "list"),
        ("api-key", "revoke", "abc"),
        ("api-key", "rotate", "abc"),
    ],
)
def test_a_configured_registry_that_is_missing_is_refused(
    tmp_path: Path, args: tuple[str, ...]
) -> None:
    missing = tmp_path / "missing.db"
    result = _server(*args, "--config", _config(tmp_path, missing))
    assert result.exit_code == 2, result.output
    assert "the database named by db_path in" in result.output
    assert "does not exist" in result.output
    assert not missing.exists()


def test_a_config_that_cannot_be_used_changes_nothing(tmp_path: Path) -> None:
    result = _server(
        "assign-role", "alice@example.com", "writer", "--config", tmp_path / "absent.yaml"
    )
    assert result.exit_code == 2, result.output
    assert rbac_store.get_roles("alice@example.com") == []


def test_a_broken_default_config_refuses_without_quoting_it(
    tmp_path: Path, _own_default_config: Path
) -> None:
    _own_default_config.write_text("scim_token: s3cret\ndb_path: [\n")
    refused = _server("assign-role", "alice@example.com", "writer")
    assert refused.exit_code == 2, refused.output
    assert "s3cret" not in refused.output
    assert rbac_store.get_roles("alice@example.com") == []

    named = tmp_path / "named.db"
    result = _server("assign-role", "alice@example.com", "writer", "--db-path", named)
    assert result.exit_code == 0, result.output


#: One command of each kind: it creates, changes or lists.
COMMANDS = [
    ("assign-role", "alice@example.com", "writer"),
    ("revoke-role", "alice@example.com", "writer"),
    ("list-scim-events",),
    ("api-key", "create", "--owner", "alice"),
    ("api-key", "list"),
    ("api-key", "revoke", "abc"),
    ("api-key", "rotate", "abc"),
]


def _seeded(db: Path) -> Path:
    rbac_store.assign_role("alice@example.com", "writer", "t", db_path=db)
    return db


@pytest.mark.parametrize("args", COMMANDS, ids=" ".join)
@pytest.mark.parametrize("source", ["flag", "config", "default config", "env", "default"])
def test_each_command_says_which_file_and_why(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    _own_default_config: Path,
    args: tuple[str, ...],
    source: str,
) -> None:
    db = _seeded(get_db_path() if source == "default" else tmp_path / "srv.db")
    extra: tuple[object, ...] = ()
    said = "from the default"
    if source == "flag":
        extra, said = ("--db-path", db), "from --db-path"
    elif source == "config":
        conf = _config(tmp_path, db)
        extra, said = ("--config", conf), f"from db_path in {conf}"
    elif source == "default config":
        _own_default_config.write_text(f"db_path: {db}\n")
        said = f"from db_path in {_own_default_config}"
    elif source == "env":
        monkeypatch.setenv("NOVAFABRIC_SERVER_DB_PATH", str(db))
        said = "from NOVAFABRIC_SERVER_DB_PATH"

    result = _server(*args, *extra)

    assert result.stderr.splitlines()[0] == f"Registry: {db.absolute()} ({said})"
    assert "does not exist" not in result.stderr
    assert "warning: this path" not in result.stderr
    assert "Registry:" not in result.stdout


def test_a_stale_default_config_is_visible_on_a_revoke(
    tmp_path: Path, _own_default_config: Path
) -> None:
    old = tmp_path / "old.db"
    _, record = api_keys.create_key("alice", ["reader"], actor="t", db_path=old)
    _own_default_config.write_text(f"db_path: {old}\n")
    result = _server("api-key", "revoke", record["key_id"])
    assert result.exit_code == 0, result.output
    assert f"Registry: {old} (from db_path in {_own_default_config})" in result.stderr


@pytest.mark.parametrize("args", [COMMANDS[0], COMMANDS[3]], ids=" ".join)
def test_a_file_that_will_be_created_is_said(tmp_path: Path, args: tuple[str, ...]) -> None:
    typo = tmp_path / "tpyo.db"
    result = _server(*args, "--config", _config(tmp_path, typo))
    assert result.exit_code == 0, result.output
    assert "does not exist and will be created" in result.stderr
    assert typo.exists()


@pytest.mark.parametrize(
    ("configured", "warning"),
    [("rel.db", "relative to the current directory"), ("~/t.db", "~ is not expanded")],
)
def test_a_relative_or_home_path_is_warned_about_and_read_as_the_server_reads_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, configured: str, warning: str
) -> None:
    work = tmp_path / "work"
    (work / "~").mkdir(parents=True)
    monkeypatch.chdir(work)
    conf = tmp_path / "server.yaml"
    conf.write_text(f"db_path: '{configured}'\n")

    result = _server("assign-role", "alice@example.com", "writer", "--config", conf)

    assert result.exit_code == 0, result.output
    assert f"Registry: {work / configured} " in result.stderr
    assert warning in result.stderr
    assert (work / configured).exists()


@pytest.mark.parametrize("args", [("list-scim-events",), ("api-key", "list")], ids=" ".join)
@pytest.mark.parametrize("named", ["--config", "--db-path"])
def test_a_damaged_default_registry_does_not_stop_a_list_of_another(
    tmp_path: Path, args: tuple[str, ...], named: str
) -> None:
    default = get_db_path()
    default.parent.mkdir(parents=True, exist_ok=True)
    default.write_bytes(b"not a database" * 100)
    db = _seeded(tmp_path / "srv.db")
    value = _config(tmp_path, db) if named == "--config" else db

    result = _server(*args, "--json", named, value)

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == []  # stdout holds the JSON and nothing else


def test_a_url_in_the_config_is_refused_without_being_shown(tmp_path: Path) -> None:
    conf = tmp_path / "server.yaml"
    conf.write_text("db_path: postgresql://nova:s3cret@db/nova\n")
    result = _server("assign-role", "alice@example.com", "writer", "--config", conf)
    assert result.exit_code == 2, result.output
    assert "s3cret" not in result.output
