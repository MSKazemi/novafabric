"""The S3 capsule store across a credential rotation, and with credentials that fail.

No cloud, container or boto3: a stand-in ``boto3`` module builds the client, so the
store's own client construction runs. As with the SDK, a client given keys signs
with those for good, and one given none asks the credential chain on every call.
The SDK's own renewal of temporary credentials is not exercised here.
"""

from __future__ import annotations

import io
import sys
import types
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from _sealed_capsule import seal_home, sealed_capsule  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from novafabric.server.app import create_app  # noqa: E402
from novafabric.server.capsule_store import CapsuleStoreUnavailableError  # noqa: E402
from novafabric.server.config import ServerConfig  # noqa: E402
from novafabric.server.routes import evidence  # noqa: E402

from ._fake_s3 import FakeClientError, FakeS3  # noqa: E402

OLD = "old-" + "fake-key"
NEW = "new-" + "fake-key"
LATER = "later-" + "fake-key"

#: How S3 answers a signature it does not take.
REFUSALS = [("ExpiredToken", 400), ("InvalidAccessKeyId", 403), ("SignatureDoesNotMatch", 403)]


class _Aws:
    """One bucket, the key it accepts, and the key the credential chain hands out."""

    def __init__(self) -> None:
        self.s3 = FakeS3()
        self.accepted = self.chain = OLD
        self.refusal = REFUSALS[0]
        self.clients: list[dict[str, Any]] = []

    def rotate(self, key: str) -> None:
        self.accepted = self.chain = key

    def client(self, **kwargs: Any) -> FakeS3:
        self.clients.append(kwargs)

        def refuse(_operation: str, _key: str) -> Exception | None:
            signer = kwargs.get("aws_access_key_id") or self.chain
            return None if signer == self.accepted else FakeClientError(*self.refusal)

        self.s3.fail = refuse
        return self.s3


@pytest.fixture
def aws(monkeypatch: pytest.MonkeyPatch) -> _Aws:
    fake = _Aws()
    boto3 = types.ModuleType("boto3")
    boto3.client = fake.client  # type: ignore[attr-defined]
    botocore = types.ModuleType("botocore")
    config = types.ModuleType("botocore.config")
    config.Config = dict  # type: ignore[attr-defined]
    botocore.config = config  # type: ignore[attr-defined]
    for name, module in (("boto3", boto3), ("botocore", botocore), ("botocore.config", config)):
        monkeypatch.setitem(sys.modules, name, module)
    for name in ("NOVA_S3_ACCESS_KEY", "NOVA_S3_SECRET_KEY"):
        monkeypatch.delenv(name, raising=False)
    return fake


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "home"
    seal_home(path, monkeypatch)
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)
    return path


@pytest.fixture(autouse=True)
def _no_bundles() -> Iterator[None]:
    evidence._BUNDLES.clear()
    yield
    evidence._BUNDLES.clear()


def _server(tmp_path: Path) -> TestClient:
    config = ServerConfig(
        db_path=str(tmp_path / "s3.db"),
        insecure_no_auth=True,
        capsule_store={"backend": "s3", "bucket": "evidence"},
    )
    return TestClient(create_app(config), raise_server_exceptions=False)


def _capsule(tmp_path: Path) -> tuple[str, bytes]:
    """The run id and the upload archive of one sealed capsule."""
    import yaml

    path = tmp_path / "staged" / "capsule"
    path.parent.mkdir(parents=True)
    sealed_capsule(path, {"logs/note.txt": "one"})
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for file in sorted(path.rglob("*")):
            if file.is_file():
                zf.write(file, file.relative_to(path).as_posix())
    return str(yaml.safe_load((path / "capsule.yaml").read_text())["run_id"]), buf.getvalue()


def _upload(client: TestClient, archive: bytes) -> Any:
    return client.post("/v0/capsules", files={"capsule": ("c.zip", archive, "application/zip")})


def _reads(client: TestClient, run_id: str) -> list[Any]:
    return [
        client.get(f"/v0/capsules/{run_id}"),
        client.get("/v0/capsules"),
        client.post("/v0/evidence", json={"run_id": run_id}),
        client.post(f"/v0/seal/{run_id}/verify"),
    ]


def _assert_unavailable(answer: Any) -> None:
    assert answer.status_code == 503, answer.text
    assert answer.json()["error"]["code"] == "capsule_store_unavailable"
    for leak in (OLD, NEW, LATER, *(code for code, _status in REFUSALS)):
        assert leak not in answer.text


def test_a_running_server_keeps_working_across_credential_rotations(
    tmp_path: Path, aws: _Aws, home: Path
) -> None:
    run_id, archive = _capsule(tmp_path)
    client = _server(tmp_path)

    aws.rotate(NEW)
    assert _upload(client, archive).status_code == 201
    aws.rotate(LATER)

    assert [a.status_code for a in _reads(client, run_id)] == [200, 200, 202, 200]
    assert _upload(client, archive).status_code == 409


def test_keys_of_another_component_are_not_pinned_to_the_server_client(
    tmp_path: Path, aws: _Aws, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``NOVA_S3_*`` keys would override the AWS chain, and so end rotation."""
    monkeypatch.setenv("NOVA_S3_ACCESS_KEY", OLD)
    monkeypatch.setenv("NOVA_S3_SECRET_KEY", "unused-" + "fake-secret")
    run_id, archive = _capsule(tmp_path)
    client = _server(tmp_path)

    aws.rotate(NEW)

    assert _upload(client, archive).status_code == 201
    assert client.get(f"/v0/capsules/{run_id}").status_code == 200
    for kwargs in aws.clients:
        assert not {"aws_access_key_id", "aws_secret_access_key"} & kwargs.keys()


@pytest.mark.parametrize("refusal", REFUSALS, ids=[code for code, _status in REFUSALS])
def test_refused_credentials_fail_closed_until_they_are_good_again(
    tmp_path: Path, aws: _Aws, home: Path, refusal: tuple[str, int]
) -> None:
    run_id, archive = _capsule(tmp_path)
    client = _server(tmp_path)
    assert _upload(client, archive).status_code == 201
    stored = dict(aws.s3.objects)
    # A local directory with the same run id must not stand in for the bucket.
    decoy = home / "capsules" / run_id
    decoy.mkdir(parents=True)
    (decoy / "capsule.yaml").write_text(f"run_id: {run_id}\nstatus: decoy\n")

    aws.refusal = refusal
    aws.accepted = NEW  # the chain still hands out the old key

    for answer in (*_reads(client, run_id), _upload(client, archive)):
        _assert_unavailable(answer)
    assert aws.s3.objects == stored
    assert not evidence._BUNDLES

    aws.chain = NEW
    assert [a.status_code for a in _reads(client, run_id)] == [200, 200, 202, 200]


def test_credentials_that_expire_during_an_upload_commit_nothing(
    tmp_path: Path, aws: _Aws, home: Path
) -> None:
    run_id, archive = _capsule(tmp_path)
    client = _server(tmp_path)

    def expire(operation: str, key: str) -> None:
        if operation == "put" and "/blobs/" in key:
            aws.accepted = NEW

    aws.s3.after = expire
    _assert_unavailable(_upload(client, archive))
    assert not [key for key in aws.s3.objects if "/commits/" in key]

    aws.s3.after = lambda _operation, _key: None
    aws.chain = NEW
    assert client.get(f"/v0/capsules/{run_id}").status_code == 404
    assert _upload(client, archive).status_code == 201


@pytest.mark.parametrize("refusal", REFUSALS, ids=[code for code, _status in REFUSALS])
def test_a_server_does_not_start_with_refused_credentials(
    tmp_path: Path, aws: _Aws, home: Path, refusal: tuple[str, int]
) -> None:
    aws.refusal = refusal
    aws.accepted = NEW

    with pytest.raises(CapsuleStoreUnavailableError):
        _server(tmp_path)

    assert aws.s3.objects == {}
