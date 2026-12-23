"""An S3 rejection during ``nova export-blob`` is the resumable-failure message, not a traceback.

``botocore`` raises ``ClientError`` (not an ``OSError``) when the store refuses a request: an
Object Lock bucket without versioning, a policy that denies the put, a throttle. The command
reports it like every other transport failure: exit 1, "Export failed (resumable ...)", and no
manifest, so a re-run finishes the export.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from botocore.exceptions import ClientError, EndpointConnectionError, NoCredentialsError
from typer.testing import CliRunner

from export_blob.helpers import make_capsule
from export_blob.test_destinations import FakeS3Client
from novafabric.cli.main import app
from novafabric.evidence.signing import generate_keypair
from novafabric.export_blob.destinations import DestinationError, S3Destination


def _denied(operation: str, code: str = "AccessDenied") -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": "Access Denied"}}, operation)


class _RejectingPuts(FakeS3Client):
    def put_object(self, **kwargs: object) -> dict[str, str]:  # type: ignore[override]
        raise _denied("PutObject")


class _RejectingHeads(FakeS3Client):
    def head_object(self, *, Bucket: str, Key: str) -> dict[str, object]:
        raise _denied("HeadObject", "403")


def _export(
    client: FakeS3Client,
    capsule_root: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *extra: str,
):
    dest = S3Destination("audit-bucket", "", "s3://audit-bucket", client=client)
    monkeypatch.setattr(
        "novafabric.export_blob.destinations.resolve_destination", lambda *a, **k: dest
    )
    capsule = make_capsule(capsule_root, "run-a")
    priv, _pub = generate_keypair(tmp_path / "keys")
    return CliRunner().invoke(
        app,
        [
            "export-blob",
            "--dest",
            "s3://audit-bucket",
            "-c",
            str(capsule),
            "--key",
            str(priv),
            *extra,
        ],
    )


@pytest.mark.parametrize("extra", [(), ("--worm",)], ids=["plain", "worm"])
def test_a_rejected_upload_of_a_new_blob_is_a_resumable_failure(
    capsule_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, extra: tuple[str, ...]
) -> None:
    client = _RejectingPuts()
    result = _export(client, capsule_root, tmp_path, monkeypatch, *extra)

    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert "Export failed (resumable" in result.output
    assert "AccessDenied" in result.output
    assert "Traceback" not in result.output
    assert client.objects == {}


def test_a_rejected_existence_check_is_a_resumable_failure(
    capsule_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = _export(_RejectingHeads(), capsule_root, tmp_path, monkeypatch)

    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert "Export failed (resumable" in result.output


# A botocore failure that is not a store's answer: no endpoint, no credentials.
# The URL holds "[/x]", which Rich reads as a markup tag unless it is escaped.
_TRANSPORT_FAILURES = [
    EndpointConnectionError(endpoint_url="http://store.invalid/[/x]"),
    NoCredentialsError(),
]


@pytest.mark.parametrize("method", ["head_object", "put_object"])
@pytest.mark.parametrize("failure", _TRANSPORT_FAILURES, ids=["endpoint", "credentials"])
def test_a_transport_failure_is_a_resumable_failure(
    capsule_root: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure: Exception,
    method: str,
) -> None:
    client = FakeS3Client()

    def fail(**kwargs: object) -> None:
        raise failure

    monkeypatch.setattr(client, method, fail)
    result = _export(client, capsule_root, tmp_path, monkeypatch)

    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert "Export failed (resumable" in result.output
    printed = "".join(result.output.split())
    assert "".join(str(failure).split()) in printed


def test_a_client_that_cannot_be_built_is_a_destination_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import boto3

    def fail(*args: object, **kwargs: object) -> None:
        raise NoCredentialsError()

    monkeypatch.setattr(boto3, "client", fail)
    with pytest.raises(DestinationError, match="Unable to locate credentials"):
        S3Destination("audit-bucket", "", "s3://audit-bucket")


def test_an_endpoint_url_without_a_scheme_is_a_destination_error(
    capsule_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVA_S3_ENDPOINT_URL", "store.invalid:9000")
    capsule = make_capsule(capsule_root, "run-a")
    priv, _pub = generate_keypair(tmp_path / "keys")
    result = CliRunner().invoke(
        app,
        ["export-blob", "--dest", "s3://audit-bucket", "-c", str(capsule), "--key", str(priv)],
    )

    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert "cannot open an S3 client" in result.output
    assert "Traceback" not in result.output
