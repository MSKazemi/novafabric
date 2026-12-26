"""``--backend s3|minio|ceph_rgw`` finds its bucket in the ``NOVA_S3_*`` settings.

``nova rebuild-metadata-db``, ``nova backup create --profile manifest`` and ``nova restore``
name only the backend. It was built with no bucket, so every one of them ended with
"missing 1 required positional argument: 'bucket'" for every real store.

No network here: S3 is moto, in this process, or a stand-in that cannot be reached.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.object_capsule_store.backend_router import InMemoryWormAdapter, make_adapter
from novafabric.object_capsule_store.cas import compute_sha256
from novafabric.object_capsule_store.manifest_chain import ManifestChainWriter
from novafabric.object_capsule_store.worm.s3 import S3WormAdapter

pytest.importorskip("boto3")

runner = CliRunner()
ENDPOINT = "http://127.0.0.1:9"
BUCKET = "capsules"


@pytest.fixture(autouse=True)
def _environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("BUCKET", "ENDPOINT_URL", "ACCESS_KEY", "SECRET_KEY"):
        monkeypatch.delenv(f"NOVA_S3_{name}", raising=False)
    monkeypatch.delenv("NOVA_OCS_BACKEND", raising=False)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "x")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "y")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("COLUMNS", "300")
    monkeypatch.chdir(tmp_path)


@pytest.fixture
def bucket(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """A moto bucket with Object Lock that holds one chain of two commits."""
    moto = pytest.importorskip("moto")
    monkeypatch.setenv("NOVA_S3_BUCKET", BUCKET)
    with moto.mock_aws():
        import boto3

        client = boto3.client("s3")
        client.create_bucket(Bucket=BUCKET, ObjectLockEnabledForBucket=True)
        adapter = InMemoryWormAdapter()
        writer = ManifestChainWriter(adapter)
        for payload in (b"one", b"two"):
            sha = compute_sha256(payload)
            key = f"capsules/acme/{sha[:4]}/{sha}/data.zst"
            adapter.put_object(key, payload, sha256_hex=sha, retention_days=1)
            writer.append("acme", "run-1", capsule_uri=key, capsule_sha256=sha)
        # Copied without retention: moto refuses the checksum header a locked put sends.
        for key in adapter.all_keys():
            client.put_object(Bucket=BUCKET, Key=key, Body=adapter.get_object(key))
        yield


@pytest.mark.parametrize("backend", ["s3", "minio", "ceph_rgw"])
def test_the_adapter_uses_the_s3_settings(
    backend: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    key_id, key = "id-" + "one", "hidden-" + "word"
    monkeypatch.setenv("NOVA_S3_BUCKET", BUCKET)
    monkeypatch.setenv("NOVA_S3_ENDPOINT_URL", ENDPOINT)
    monkeypatch.setenv("NOVA_S3_ACCESS_KEY", key_id)
    monkeypatch.setenv("NOVA_S3_SECRET_KEY", key)
    adapter: Any = make_adapter(backend)
    assert adapter._bucket == BUCKET
    assert adapter._client.meta.endpoint_url == ENDPOINT
    assert adapter._client.meta.config.connect_timeout == 10
    credentials = adapter._client._request_signer._credentials
    assert (credentials.access_key, credentials.secret_key) == (key_id, key)


def test_s3_needs_no_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVA_S3_BUCKET", BUCKET)
    adapter: Any = make_adapter("s3")
    host = urlsplit(adapter._client.meta.endpoint_url).hostname
    assert host is not None and host.endswith(".amazonaws.com")


def test_arguments_win_over_the_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVA_S3_BUCKET", "other")
    adapter: Any = make_adapter("s3", bucket=BUCKET, client=object())
    assert adapter._bucket == BUCKET


@pytest.mark.parametrize(
    ("backend", "settings", "named"),
    [
        ("s3", {}, "NOVA_S3_BUCKET"),
        ("s3", {"NOVA_S3_BUCKET": ""}, "NOVA_S3_BUCKET"),
        ("minio", {"NOVA_S3_ENDPOINT_URL": ENDPOINT}, "NOVA_S3_BUCKET"),
        ("minio", {"NOVA_S3_BUCKET": BUCKET}, "NOVA_S3_ENDPOINT_URL"),
        ("ceph_rgw", {"NOVA_S3_BUCKET": BUCKET}, "NOVA_S3_ENDPOINT_URL"),
        ("gcs", {}, "bucket_name"),
    ],
)
@pytest.mark.parametrize("command", ["rebuild", "backup"])
def test_a_missing_setting_is_named(
    command: str, backend: str, settings: dict[str, str], named: str, tmp_path: Path
) -> None:
    args = {
        "rebuild": ["rebuild-metadata-db", "--target-db", "out.db"],
        "backup": ["backup", "create", "--profile", "manifest", "--output", "b.tar.gz"],
    }[command]
    result = runner.invoke(app, [*args, "--backend", backend], env=settings)
    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert named in result.output
    assert "positional argument" not in result.output
    assert not (tmp_path / "out.db").exists()


def test_rebuild_reads_the_configured_bucket(bucket: None, tmp_path: Path) -> None:
    result = runner.invoke(
        app, ["rebuild-metadata-db", "--backend", "s3", "--target-db", "out.db"]
    )
    assert result.exit_code == 0, result.output
    with sqlite3.connect(tmp_path / "out.db") as conn:
        assert conn.execute("SELECT count(*) FROM capsules").fetchone() == (2,)


def test_backup_and_restore_use_the_configured_bucket(
    bucket: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.registry.store import get_connection, init_schema

    home = tmp_path / "home"
    home.mkdir()
    conn = get_connection(home / "registry.db")
    init_schema(conn)
    conn.close()
    made = runner.invoke(
        app,
        ["backup", "create", "--profile", "manifest", "--backend", "s3",
         "--home", str(home), "--output", str(tmp_path / "b.tar.gz")],
    )
    assert made.exit_code == 0, made.output

    from novafabric.backup.restore import restore_backup

    monkeypatch.setenv("NOVA_OCS_BACKEND", "s3")
    out = restore_backup(
        tmp_path / "b.tar.gz", home=tmp_path / "restored",
        audit_log_path=tmp_path / "audit/audit.jsonl",
    )
    assert out.ok is True, [step for step in out.steps if not step.ok]


def test_rebuild_reports_a_store_it_cannot_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The listing is the first call to the store; a failure there was a traceback."""

    def unreachable(self: Any, prefix: str) -> Iterator[str]:
        raise ConnectionError("Could not connect to the endpoint")
        yield ""

    monkeypatch.setattr(S3WormAdapter, "iter_objects", unreachable)
    monkeypatch.setenv("NOVA_S3_BUCKET", BUCKET)
    result = runner.invoke(
        app, ["rebuild-metadata-db", "--backend", "s3", "--target-db", "out.db"]
    )
    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert "Could not connect to the endpoint" in result.output
    assert not (tmp_path / "out.db").exists()


SECRET = "hidden-" + "word"
ENDPOINTS_WITH_A_SECRET = [
    f"http://nova:{SECRET}@127.0.0.1:1",
    f"http://127.0.0.1:1/?key={SECRET}",
    f"http://127.0.0.1:1/#{SECRET}",
    f"nova:{SECRET}@127.0.0.1",
]


@pytest.mark.parametrize("endpoint", ENDPOINTS_WITH_A_SECRET)
@pytest.mark.parametrize("backend", ["s3", "minio"])
@pytest.mark.parametrize("command", ["rebuild", "backup"])
def test_a_store_error_does_not_quote_a_password_of_the_endpoint_url(
    command: str, backend: str, endpoint: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.registry.store import get_connection, init_schema

    home = tmp_path / "home"
    home.mkdir()
    conn = get_connection(home / "registry.db")
    init_schema(conn)
    conn.close()
    args = {
        "rebuild": ["rebuild-metadata-db", "--target-db", "out.db"],
        "backup": ["backup", "create", "--profile", "manifest", "--home", str(home),
                   "--output", "b.tar.gz"],
    }[command]
    monkeypatch.setenv("AWS_MAX_ATTEMPTS", "1")
    monkeypatch.setenv("NOVA_S3_BUCKET", BUCKET)
    monkeypatch.setenv("NOVA_S3_ENDPOINT_URL", endpoint)
    result = runner.invoke(app, [*args, "--backend", backend])
    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert SECRET not in result.output
    assert "details not shown" in " ".join(result.output.split())


@pytest.mark.parametrize("endpoint", ENDPOINTS_WITH_A_SECRET)
def test_restore_does_not_quote_a_password_of_the_endpoint_url(
    bucket: None, endpoint: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.backup.restore import RestoreError, restore_backup
    from novafabric.registry.store import get_connection, init_schema

    home = tmp_path / "home"
    home.mkdir()
    conn = get_connection(home / "registry.db")
    init_schema(conn)
    conn.close()
    made = runner.invoke(
        app,
        ["backup", "create", "--profile", "manifest", "--backend", "s3",
         "--home", str(home), "--output", str(tmp_path / "b.tar.gz")],
    )
    assert made.exit_code == 0, made.output
    monkeypatch.setenv("AWS_MAX_ATTEMPTS", "1")
    monkeypatch.setenv("NOVA_S3_ENDPOINT_URL", endpoint)

    def refused(*_args: Any, **_kwargs: Any) -> Any:
        from botocore.exceptions import EndpointConnectionError

        raise EndpointConnectionError(endpoint_url=endpoint)

    monkeypatch.setattr(S3WormAdapter, "object_exists", refused)
    with pytest.raises(RestoreError) as caught:
        restore_backup(
            tmp_path / "b.tar.gz", home=tmp_path / "restored", backend="s3",
            audit_log_path=tmp_path / "audit/audit.jsonl",
        )
    assert SECRET not in str(caught.value)
    assert "details not shown" in str(caught.value)


def test_a_run_that_cannot_be_read_does_not_quote_the_password(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The store lists its keys and then fails: a warning of the rebuild, not its end."""
    from novafabric.object_capsule_store.checkpoint import CheckpointCompactor
    from novafabric.object_capsule_store.rebuild import rebuild_metadata_db, verify_capsule

    endpoint = ENDPOINTS_WITH_A_SECRET[0]
    monkeypatch.setenv("NOVA_S3_ENDPOINT_URL", endpoint)
    store = InMemoryWormAdapter()
    ManifestChainWriter(store).append(
        "acme", "run-1", capsule_uri="capsules/acme/x", capsule_sha256="0" * 64
    )

    def lost(*_args: Any, **_kwargs: Any) -> Any:
        raise ConnectionError(f'Could not connect to the endpoint URL: "{endpoint}/x"')

    monkeypatch.setattr(store, "get_object", lost)
    assert SECRET not in str(verify_capsule(store, "capsules/acme/x", "0" * 64).error)
    monkeypatch.setattr(CheckpointCompactor, "replay_checked", lost)
    report = rebuild_metadata_db(store, "", target_db=str(tmp_path / "o.db"))
    assert report.failures == 1
    assert SECRET not in "".join(report.integrity_warnings)
    assert "details not shown" in "".join(report.integrity_warnings)


def test_novafabric_own_error_is_kept_with_a_secret_in_the_endpoint_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from novafabric.object_capsule_store._failure import store_failure_text
    from novafabric.object_capsule_store.exceptions import ChainIntegrityError

    own = ChainIntegrityError(tenant="a@example.org", run_id="r", reason="commit 2 is missing")
    assert store_failure_text(own) == str(own)
    monkeypatch.setenv("NOVA_S3_ENDPOINT_URL", ENDPOINTS_WITH_A_SECRET[1])
    assert store_failure_text(own) == str(own)
    quoting = ChainIntegrityError(
        tenant="t", run_id="r", reason=f"cannot read: {ENDPOINTS_WITH_A_SECRET[0]}"
    )
    assert SECRET not in store_failure_text(quoting)
