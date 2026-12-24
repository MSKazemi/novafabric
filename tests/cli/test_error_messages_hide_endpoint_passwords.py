"""An error or result that names an endpoint shows neither its password nor a key in its URL.

Three commands did: ``nova server revoke-token`` printed ``--server`` as given, the S3
commands printed botocore's text, which quotes the endpoint URL, and a restore printed
libpq's text for a DSN it could not parse, which quotes the part it stopped at.

No network here: the HTTP, S3 and Postgres clients are replaced or fail before they connect.
"""

from __future__ import annotations

import subprocess
import traceback
from pathlib import Path
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app

runner = CliRunner()
SECRET = "hidden-" + "word"
WITH_SECRET = [f"http://nova:{SECRET}@h.invalid:9000", f"http://h.invalid:9000/?key={SECRET}"]
PLAIN = "http://h.invalid:9000"


def _revoke(url: str, *extra: str) -> Any:
    return runner.invoke(app, ["server", "revoke-token", "jti-1", "--server", url, *extra])


# -- nova server revoke-token ---------------------------------------------------


@pytest.mark.parametrize("url", [*WITH_SECRET, PLAIN])
def test_revoke_token_names_an_unreachable_server_without_its_password(
    url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def post(*_args: Any, **_kwargs: Any) -> Any:
        raise httpx.ConnectError("Connection refused")

    monkeypatch.setattr(httpx, "post", post)
    result = _revoke(url, "--token", "t")
    assert result.exit_code == 1
    assert SECRET not in result.output
    assert "Could not reach http://h.invalid:9000" in result.output
    assert "Connection refused" in result.output


@pytest.mark.parametrize("already", [False, True])
@pytest.mark.parametrize("url", WITH_SECRET)
def test_revoke_token_confirms_without_the_password(
    url: str, already: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[str] = []

    def post(target: str, **_kwargs: Any) -> httpx.Response:
        asked.append(target)
        return httpx.Response(200, json={"revoked": True, "already_revoked": already})

    monkeypatch.setattr(httpx, "post", post)
    result = _revoke(url, "--token", "t")
    assert result.exit_code == 0
    assert SECRET not in result.output
    assert "revoked on http://h.invalid:9000" in result.output
    assert SECRET in asked[0]  # the request itself still uses the URL as given


# -- S3 ---------------------------------------------------------------------------


@pytest.fixture
def s3_env(monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("boto3")
    for name, value in {
        "AWS_ACCESS_KEY_ID": "x",
        "AWS_SECRET_ACCESS_KEY": "y",
        "AWS_DEFAULT_REGION": "us-east-1",
        "AWS_MAX_ATTEMPTS": "1",
    }.items():
        monkeypatch.setenv(name, value)
    for name in ("NOVA_S3_ENDPOINT_URL", "AWS_ENDPOINT_URL", "AWS_ENDPOINT_URL_S3"):
        monkeypatch.delenv(name, raising=False)
    from botocore.exceptions import EndpointConnectionError
    from botocore.httpsession import URLLib3Session

    def send(_self: Any, request: Any) -> Any:
        raise EndpointConnectionError(endpoint_url=request.url)

    monkeypatch.setattr(URLLib3Session, "send", send)


@pytest.mark.parametrize("variable", [None, "NOVA_S3_ENDPOINT_URL", "AWS_ENDPOINT_URL"])
@pytest.mark.parametrize("url", [*WITH_SECRET, f"nova:{SECRET}@h.invalid"])
def test_storage_validate_does_not_quote_the_endpoint_password(
    url: str, variable: str | None, s3_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    if variable:
        monkeypatch.setenv(variable, url)
    result = runner.invoke(
        app, ["storage", "validate", *([] if variable else ["--endpoint", url])]
    )
    assert result.exit_code == 1
    assert SECRET not in result.output
    assert "Error connecting to S3: " in result.output
    assert "may hold a password" in result.output


def test_storage_validate_keeps_the_details_of_a_plain_endpoint(s3_env: None) -> None:
    result = runner.invoke(app, ["storage", "validate", "--endpoint", PLAIN])
    assert result.exit_code == 1
    assert f'Could not connect to the endpoint URL: "{PLAIN}/' in result.output


@pytest.mark.parametrize("url", [*WITH_SECRET, PLAIN])
def test_storage_validate_reports_success_without_the_password(
    url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.storage.nova_object_store import NovaObjectStore

    monkeypatch.setattr(
        NovaObjectStore,
        "validate",
        lambda self: {"bucket": self.bucket, "endpoint": self.endpoint_url},
    )
    result = runner.invoke(app, ["storage", "validate", "--endpoint", url])
    assert result.exit_code == 0
    assert SECRET not in result.output
    assert "http://h.invalid:9000" in result.output


@pytest.mark.parametrize("url", [*WITH_SECRET, f"nova:{SECRET}@h.invalid"])
def test_an_s3_destination_does_not_quote_the_endpoint_password(url: str, s3_env: None) -> None:
    from novafabric.export_blob.destinations import DestinationError, S3Destination

    digest = "sha256:" + "a" * 64

    def use(action: str) -> str:
        destination = S3Destination("bucket", "p/", "s3://bucket/p", endpoint_url=url)
        if action == "exists":
            destination.blob_exists(digest)
        elif action == "get":
            destination.get_blob(digest)
        elif action == "put":
            destination.put_blob(digest, b"x")
        return destination.lock_blob(digest) or "locked"

    for action in ("exists", "get", "put", "lock"):
        try:
            shown = use(action)
        except DestinationError as exc:
            shown = "".join(traceback.format_exception(exc))
        assert SECRET not in shown, action
        assert "may hold a password" in shown, action


def test_an_s3_destination_keeps_the_details_of_a_plain_endpoint(s3_env: None) -> None:
    from novafabric.export_blob.destinations import DestinationError, S3Destination

    destination = S3Destination("bucket", "p/", "s3://bucket/p", endpoint_url=PLAIN)
    with pytest.raises(DestinationError, match="Could not connect to the endpoint URL"):
        destination.blob_exists("sha256:" + "a" * 64)


# -- restore and backup ------------------------------------------------------------

UNPARSABLE = [
    f"postgresql://nova:{SECRET}%zz@h.invalid/nova",
    f"postgresql://h.invalid/nova?password={SECRET}%zz",
    f"host=h.invalid dbname=nova password=two {SECRET}",
]


@pytest.mark.parametrize("dsn", UNPARSABLE)
def test_restore_does_not_quote_a_dsn_it_cannot_parse(dsn: str) -> None:
    pytest.importorskip("psycopg")
    from novafabric.backup import restore

    for check in (
        lambda: restore._check_target_db(dsn, force=False),
        lambda: restore._schema_state(dsn, ["public"]),
    ):
        with pytest.raises(restore.RestoreError) as caught:
            check()
        assert SECRET not in "".join(traceback.format_exception(caught.value))
        assert "could not be parsed" in str(caught.value)


def test_restore_keeps_a_server_error_without_the_password(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    psycopg = pytest.importorskip("psycopg")
    from novafabric.backup import restore

    dsn = f"postgresql://nova:{SECRET}@h.invalid/nova"

    def connect(*_args: Any, **_kwargs: Any) -> Any:
        raise psycopg.errors.UndefinedTable(f'relation "runs" does not exist ({SECRET})')

    monkeypatch.setattr(psycopg, "connect", connect)
    with pytest.raises(restore.RestoreError) as caught:
        restore._check_target_db(dsn, force=False)
    assert 'relation "runs" does not exist' in str(caught.value)
    assert SECRET not in str(caught.value)


def test_a_failed_dump_does_not_show_the_password(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.backup import create

    def pg_dump(argv: list[str], **_kwargs: Any) -> Any:
        return subprocess.CompletedProcess(argv, 1, "", f"pg_dump: error: bad value {SECRET}")

    monkeypatch.setattr(create.shutil, "which", lambda _name: "/usr/bin/pg_dump")
    monkeypatch.setattr(create.subprocess, "run", pg_dump)
    with pytest.raises(create.BackupCreateError, match="pg_dump: error: bad value") as caught:
        create._run_pg_dump(f"postgresql://nova:{SECRET}@h.invalid/nova", tmp_path / "d")
    assert SECRET not in str(caught.value)
