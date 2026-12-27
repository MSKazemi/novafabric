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
    assert "configured db_path does not exist" in result.output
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
