"""Commands given an endpoint they cannot use end soon, with a message and no traceback.

Bugs, each from a command a person runs:

* A Postgres host that drops packets held a command for 130 seconds per address,
  psycopg's own default, and an S3 endpoint for 60 seconds per attempt.
* ``nova verify``, ``nova ledger verify`` and ``nova seal log verify`` ended in a
  traceback when the seal log's database did not answer.
* ``nova server revoke-token`` and ``nova export-evidence --timestamp-url`` ended in a
  traceback for a malformed URL: ``httpx.InvalidURL`` is not an ``httpx.HTTPError``.
* ``nova db upgrade --backend postgres`` printed the traceback of its alembic child.

No network here: ``psycopg.connect`` is replaced, and sockets refuse to be used.
"""

from __future__ import annotations

import json
import shutil
import socket
import sqlite3
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from typer.testing import CliRunner

from novafabric.cli.main import app

psycopg = pytest.importorskip("psycopg")

runner = CliRunner()
SECRET = "hidden-" + "word"
DSN = f"postgresql://nova:{SECRET}@db.invalid:5432/nova"
#: The longest a command may wait for one address to accept a connection.
LONGEST_S = 30
GOLDEN = next((Path(__file__).parents[1] / "fixtures/golden-capsule").rglob("capsule.yaml")).parent


@pytest.fixture(autouse=True)
def _alone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("this test may not use the network")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home/nf"))
    (tmp_path / "home/nf").mkdir(parents=True)
    for name in ("PGCONNECT_TIMEOUT", "PGSERVICE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)


@pytest.fixture
def dialled(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """The wait, in seconds, psycopg would allow each connection that was tried."""
    from psycopg.conninfo import conninfo_to_dict, timeout_from_conninfo

    waits: list[int] = []

    def connect(dsn: str, **kwargs: Any) -> Any:
        kwargs = {k: v for k, v in kwargs.items() if k not in ("autocommit", "row_factory")}
        waits.append(timeout_from_conninfo(conninfo_to_dict(dsn, **kwargs)))
        raise psycopg.errors.ConnectionTimeout("connection timeout expired")

    monkeypatch.setattr(psycopg, "connect", connect)
    return waits


def _one_message(result: Any, code: int) -> str:
    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert result.exit_code == code, result.output
    assert "Traceback" not in result.output
    assert SECRET not in result.output
    return " ".join(result.output.split())


def _registry_db(path: Path) -> Path:
    from novafabric.registry import store

    connection = store.get_connection(path)
    store.init_schema(connection)
    connection.close()
    return path


def _metadata_db(path: Path) -> Path:
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE runs (run_id TEXT, tenant_id TEXT)")
    conn.close()
    return path


def _key(path: Path) -> Path:
    path.write_bytes(
        Ed25519PrivateKey.generate().private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    path.chmod(0o600)
    return path


# -- how long a Postgres command waits ---------------------------------------


def test_registry_migration_does_not_wait_minutes(tmp_path: Path, dialled: list[int]) -> None:
    source = _registry_db(tmp_path / "registry.db")
    result = runner.invoke(
        app, ["migrate-to-postgres", "--source", str(source), "--target", DSN]
    )
    assert "cannot connect to Postgres at db.invalid/nova" in _one_message(result, 2)
    assert dialled and max(dialled) <= LONGEST_S


def test_metadata_migration_does_not_wait_minutes(tmp_path: Path, dialled: list[int]) -> None:
    source = _metadata_db(tmp_path / "metadata.db")
    result = runner.invoke(
        app, ["db", "migrate-to-postgres", "--source", str(source), "--target", DSN]
    )
    assert "cannot connect to Postgres at db.invalid/nova" in _one_message(result, 2)
    assert dialled and max(dialled) <= LONGEST_S


def test_doctor_does_not_wait_minutes(dialled: list[int]) -> None:
    result = runner.invoke(
        app, ["doctor", "--check-storage", "--backend", "postgres", "--postgres-dsn", DSN]
    )
    assert "cannot connect to Postgres at db.invalid/nova" in _one_message(result, 1)
    assert dialled and max(dialled) <= LONGEST_S


@pytest.mark.parametrize("track", ["metadata", "registry"])
def test_db_upgrade_names_the_problem_without_a_traceback(
    track: str, dialled: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_child(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("alembic was started against a database that does not answer")

    monkeypatch.setattr(subprocess, "run", no_child)
    for name in ("NOVAFABRIC_METADATA_DSN", "NOVAFABRIC_POSTGRES_DSN"):
        monkeypatch.setenv(name, DSN)
    result = runner.invoke(app, ["db", "upgrade", "--backend", "postgres", "--track", track])
    assert "cannot connect to Postgres at db.invalid/nova" in _one_message(result, 1)
    assert len(dialled) == 1 and dialled[0] <= LONGEST_S


@pytest.mark.parametrize("track", ["metadata", "registry"])
@pytest.mark.parametrize("dsn", ["nonsense", f"mysql://nova:{SECRET}@h/nova"])
def test_db_upgrade_refuses_a_dsn_that_is_not_a_postgres_url(
    track: str, dsn: str, dialled: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    variable = {"metadata": "NOVAFABRIC_METADATA_DSN", "registry": "NOVAFABRIC_POSTGRES_DSN"}[track]
    monkeypatch.setenv(variable, dsn)
    result = runner.invoke(app, ["db", "upgrade", "--backend", "postgres", "--track", track])
    assert f"{variable} is not a postgresql:// URL" in _one_message(result, 2)
    assert dialled == []


def test_backup_does_not_wait_minutes_and_bounds_pg_dump(
    tmp_path: Path, dialled: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.backup import create

    children: list[dict[str, str]] = []

    def pg_dump(argv: list[str], **kwargs: Any) -> Any:
        children.append(kwargs["env"])
        return subprocess.CompletedProcess(argv, 1, "", "pg_dump: error: timeout expired")

    monkeypatch.setattr(create.shutil, "which", lambda _name: "/usr/bin/pg_dump")
    monkeypatch.setattr(create.subprocess, "run", pg_dump)
    with pytest.raises(create.BackupCreateError, match="timeout expired"):
        create._dump_with_consistent_counts(DSN, tmp_path / "dump")
    assert dialled and max(dialled) <= LONGEST_S
    assert 0 < int(children[0]["PGCONNECT_TIMEOUT"]) <= LONGEST_S


def test_restore_does_not_wait_minutes(dialled: list[int]) -> None:
    from novafabric.backup import restore

    with pytest.raises(restore.RestoreError, match="Cannot reach the target database"):
        restore._check_target_db(DSN, force=False)
    assert dialled and max(dialled) <= LONGEST_S


@pytest.mark.parametrize(
    ("dsn", "env"),
    [
        (DSN + "?connect_timeout=90", {}),
        ("host=db.invalid dbname=nova connect_timeout = 90", {}),
        (DSN, {"PGCONNECT_TIMEOUT": "90"}),
    ],
)
def test_a_wait_the_operator_chose_is_kept(
    dsn: str, env: dict[str, str], dialled: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    runner.invoke(
        app, ["doctor", "--check-storage", "--backend", "postgres", "--postgres-dsn", dsn]
    )
    assert dialled == [90]


@pytest.mark.parametrize("dsn", ["service=nova", "postgresql:///?service=nova"])
def test_a_service_file_may_hold_the_wait_so_none_is_added(dsn: str) -> None:
    from novafabric._dsn import connect_bounds

    assert connect_bounds(dsn) == {}
    assert connect_bounds("postgresql://db.service.consul/nova") != {}


# -- a seal log in Postgres that does not answer ------------------------------


def test_seal_log_verify_says_the_log_cannot_be_reached(dialled: list[int]) -> None:
    result = runner.invoke(app, ["seal", "log", "verify", "--db", DSN])
    message = _one_message(result, 2)
    assert "the seal log cannot be reached" in message and "db.invalid/nova" in message
    assert dialled and max(dialled) <= LONGEST_S


def test_ledger_verify_does_not_call_an_unreachable_log_a_merkle_failure(
    tmp_path: Path, dialled: list[int]
) -> None:
    capsule = tmp_path / "capsule"
    shutil.copytree(GOLDEN, capsule)
    key = _key(tmp_path / "k.pem")
    anchored = runner.invoke(app, ["ledger", "anchor", str(capsule), "--key", str(key)])
    assert anchored.exit_code == 0, anchored.output
    result = runner.invoke(app, ["ledger", "verify", str(capsule), "--merkle-db", DSN])
    assert "the seal log cannot be reached" in _one_message(result, 2)
    assert dialled


@pytest.mark.parametrize("as_json", [False, True])
def test_verify_says_the_log_cannot_be_reached(
    as_json: bool, tmp_path: Path, dialled: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = tmp_path / "capsule"
    shutil.copytree(GOLDEN, capsule)
    made = runner.invoke(app, ["seal", "init"])
    assert made.exit_code == 0, made.output
    config = next((tmp_path / "home").rglob("novaseal.yaml"))
    settings = yaml.safe_load(config.read_text(encoding="utf-8"))
    settings["merkle_db"] = DSN
    config.write_text(yaml.safe_dump(settings), encoding="utf-8")
    monkeypatch.setenv("NOVAFABRIC_SEAL_CONFIG", str(config))

    result = runner.invoke(app, ["verify", str(capsule), *(["--json"] if as_json else [])])
    assert "the seal log cannot be reached" in _one_message(result, 1)
    assert dialled
    if as_json:
        document = json.loads(result.stdout)
        assert document["valid"] is False and "cannot be reached" in document["error"]


# -- S3 -----------------------------------------------------------------------


def test_storage_validate_bounds_the_wait_and_keeps_the_retries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from novafabric.storage import nova_object_store

    seen: list[dict[str, Any]] = []

    class Store:
        def __init__(self, **kwargs: Any) -> None:
            seen.append(kwargs)

        def validate(self) -> str:
            return "ok"

    monkeypatch.setattr(nova_object_store, "NovaObjectStore", Store)
    assert runner.invoke(app, ["storage", "validate", "--endpoint", "http://h:9000"]).exit_code == 0
    assert seen[0]["client_options"] == {"connect_timeout": 10}


def test_an_s3_destination_bounds_the_wait_and_keeps_the_retries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pytest.importorskip("boto3")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "x")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "y")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("NOVA_S3_ENDPOINT_URL", "http://store.invalid:9000")
    import boto3

    from novafabric.export_blob.destinations import S3Destination

    config = S3Destination("bucket", "p/", "s3://bucket/p")._client.meta.config
    plain = boto3.client("s3").meta.config
    assert config.connect_timeout == 10
    assert (config.read_timeout, config.retries) == (plain.read_timeout, plain.retries)


# -- URLs httpx refuses before it connects --------------------------------------

BAD_URLS = [
    "http://h:notaport",
    "http://[::1",
    "http://h\x01/",
    "http://\udcff",
    f"http://nova:{SECRET}/x@h",
]


@pytest.mark.parametrize("url", BAD_URLS)
def test_revoke_token_refuses_a_malformed_server_url(url: str) -> None:
    result = runner.invoke(
        app, ["server", "revoke-token", "jti-1", "--reason", "lost", "--server", url]
    )
    assert "--server is not a valid URL" in _one_message(result, 2)


@pytest.mark.parametrize("url", BAD_URLS)
def test_a_malformed_timestamp_url_is_a_timestamp_failure(url: str, tmp_path: Path) -> None:
    capsule = tmp_path / "capsule"
    shutil.copytree(GOLDEN, capsule)
    result = runner.invoke(
        app,
        ["export-evidence", str(capsule), "--output", str(tmp_path / "e.zip"),
         "--key", str(_key(tmp_path / "k.pem")), "--timestamp", "--timestamp-url", url],
    )
    assert "RFC 3161 timestamp failed: the TSA URL is not valid" in _one_message(result, 1)


def test_the_next_timestamp_authority_is_tried_after_a_malformed_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from novafabric.trust import _rfc3161

    asked = _rfc3161.add_rfc3161_timestamp
    monkeypatch.setattr(
        _rfc3161, "add_rfc3161_timestamp",
        lambda body, url: b"token" if url == "https://tsa.example/tsr" else asked(body, url),
    )
    token = _rfc3161.add_rfc3161_timestamp_with_fallback(
        b"envelope", ["http://h:notaport", "https://tsa.example/tsr"]
    )
    assert token == (b"token", "https://tsa.example/tsr")
