"""``--worm`` over a destination that already holds member blobs."""

from __future__ import annotations

import io
import os
import stat
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from typer.testing import CliRunner

from export_blob.helpers import make_capsule
from export_blob.test_destinations import FakeS3Client
from novafabric.cli.main import app
from novafabric.evidence.signing import generate_keypair
from novafabric.export_blob.destinations import (
    LocalDirDestination,
    S3Destination,
    blob_key,
    worm_retain_until,
)
from novafabric.export_blob.models import MANIFEST_FILENAME, WormIntent
from novafabric.export_blob.service import CapsuleSelection, ExportResult, export_batch
from novafabric.storage._s3_worm import WormLockUnverifiedError

_UNLOCKED_KEY = "dev.novafabric.worm_unlocked"


def _selection(capsule_root: Path) -> CapsuleSelection:
    capsule = make_capsule(capsule_root, "run-a")
    return CapsuleSelection([capsule], query=None, query_resolved_at="2026-07-14T00:00:00Z")


def _worm() -> WormIntent:
    return WormIntent(mode="compliance", retain_until=worm_retain_until(7))


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def _blob(root: Path, result: ExportResult) -> Path:
    return root / blob_key(result.manifest.members[0].content_hash)


class TestLocal:
    def _plain(self, capsule_root: Path, tmp_path: Path, signer):
        selection = _selection(capsule_root)
        dest = LocalDirDestination(tmp_path / "out")
        blob = _blob(dest.root, export_batch(selection, dest, signer))
        blob.chmod(0o644)
        return selection, dest, blob

    def test_existing_blob_is_locked(self, capsule_root: Path, tmp_path: Path, signer) -> None:
        selection, dest, blob = self._plain(capsule_root, tmp_path, signer)
        result = export_batch(selection, dest, signer, worm=_worm())

        assert _mode(blob) == 0o444
        assert (result.written, result.skipped) == (0, 1)
        assert result.unlocked == {}
        assert result.manifest.worm is not None

    def test_plain_rerun_leaves_mode_alone(
        self, capsule_root: Path, tmp_path: Path, signer
    ) -> None:
        selection, dest, blob = self._plain(capsule_root, tmp_path, signer)
        export_batch(selection, dest, signer)
        assert _mode(blob) == 0o644

    def test_altered_blob_is_listed_unlocked(
        self, capsule_root: Path, tmp_path: Path, signer
    ) -> None:
        selection, dest, blob = self._plain(capsule_root, tmp_path, signer)
        blob.write_bytes(b"not the member")
        result = export_batch(selection, dest, signer, worm=_worm())

        member = result.manifest.members[0]
        assert list(result.unlocked) == [member.content_hash]
        assert result.manifest.worm is None
        assert result.manifest.extensions is not None
        listed = result.manifest.extensions[_UNLOCKED_KEY]
        assert [entry["content_hash"] for entry in listed] == [member.content_hash]
        assert _mode(blob) == 0o644

    def test_linked_blob_is_not_followed(
        self, capsule_root: Path, tmp_path: Path, signer
    ) -> None:
        selection, dest, blob = self._plain(capsule_root, tmp_path, signer)
        elsewhere = tmp_path / "elsewhere"
        blob.rename(elsewhere)
        blob.symlink_to(elsewhere)
        result = export_batch(selection, dest, signer, worm=_worm())

        assert len(result.unlocked) == 1
        assert result.manifest.worm is None
        assert _mode(elsewhere) == 0o644

    def test_chmod_refused_is_listed_unlocked(
        self, capsule_root: Path, tmp_path: Path, signer, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        selection, dest, blob = self._plain(capsule_root, tmp_path, signer)
        real_fchmod = os.fchmod

        def refuse(fd: int, mode: int) -> None:
            if os.fstat(fd).st_ino == blob.stat().st_ino:
                raise PermissionError("not the owner")
            real_fchmod(fd, mode)

        monkeypatch.setattr(os, "fchmod", refuse)
        result = export_batch(selection, dest, signer, worm=_worm())
        assert len(result.unlocked) == 1
        assert result.manifest.worm is None

    @pytest.mark.parametrize("altered", [False, True])
    def test_cli_claims_worm_only_when_applied(
        self, capsule_root: Path, tmp_path: Path, altered: bool
    ) -> None:
        capsule = make_capsule(capsule_root, "run-a")
        priv, _pub = generate_keypair(tmp_path / "keys")
        dest = tmp_path / "out"
        args = ["export-blob", "--dest", str(dest), "-c", str(capsule), "--key", str(priv)]
        runner = CliRunner()
        assert runner.invoke(app, args).exit_code == 0
        (blob,) = (dest / "objects").iterdir()
        blob.chmod(0o644)
        if altered:
            blob.write_bytes(b"not the member")

        result = runner.invoke(app, [*args, "--worm"])

        assert (dest / MANIFEST_FILENAME).is_file()
        if altered:
            assert result.exit_code == 1, result.output
            assert "compliance until" not in result.output
            assert "NOT applied to 1 of 1" in result.output
        else:
            assert result.exit_code == 0, result.output
            assert "compliance until" in result.output
            assert _mode(blob) == 0o444


class _LockingS3Client(FakeS3Client):
    """Adds the Object Lock retention calls to the S3 double."""

    def __init__(self, *, object_lock: bool = True) -> None:
        super().__init__()
        self.object_lock = object_lock
        self.retention: dict[str, dict[str, object]] = {}

    def put_object_retention(
        self, *, Bucket: str, Key: str, Retention: dict[str, object]
    ) -> None:
        if not self.object_lock:
            raise RuntimeError("InvalidRequest: bucket is missing Object Lock configuration")
        current = self.retention.get(Key)
        if current and Retention["RetainUntilDate"] < current["RetainUntilDate"]:  # type: ignore[operator]
            raise RuntimeError("AccessDenied: COMPLIANCE retention cannot be shortened")
        self.retention[Key] = Retention

    def get_object_retention(
        self, *, Bucket: str, Key: str, VersionId: str | None = None
    ) -> dict[str, object]:
        if Key not in self.retention:
            raise RuntimeError("NoSuchObjectLockConfiguration")
        return {"Retention": self.retention[Key]}

    def get_object(self, *, Bucket: str, Key: str) -> dict[str, object]:
        if Key not in self.objects:
            return super().get_object(Bucket=Bucket, Key=Key)  # raises "not found"
        return {"Body": io.BytesIO(self.objects[Key])}


class TestS3:
    def _plain(self, capsule_root: Path, signer, client: FakeS3Client):
        selection = _selection(capsule_root)
        dest = S3Destination(
            "audit-bucket", "", "s3://audit-bucket", client=client, worm_retention_days=7
        )
        first = export_batch(selection, dest, signer)
        return selection, dest, blob_key(first.manifest.members[0].content_hash)

    def test_existing_object_gets_retention(self, capsule_root: Path, signer) -> None:
        client = _LockingS3Client()
        selection, dest, key = self._plain(capsule_root, signer, client)
        result = export_batch(selection, dest, signer, worm=_worm())

        assert result.unlocked == {}
        assert client.retention[key]["Mode"] == "COMPLIANCE"
        until = client.retention[key]["RetainUntilDate"]
        assert until > datetime.now(timezone.utc) + timedelta(days=6)  # type: ignore[operator]

    def test_longer_existing_retention_counts_as_locked(
        self, capsule_root: Path, signer
    ) -> None:
        client = _LockingS3Client()
        selection, dest, key = self._plain(capsule_root, signer, client)
        longer = {
            "Mode": "COMPLIANCE",
            "RetainUntilDate": datetime.now(timezone.utc) + timedelta(days=900),
        }
        client.retention[key] = longer
        result = export_batch(selection, dest, signer, worm=_worm())

        assert result.unlocked == {}
        assert client.retention[key] == longer

    def test_bucket_without_object_lock_is_listed_unlocked(
        self, capsule_root: Path, signer
    ) -> None:
        client = _LockingS3Client(object_lock=False)
        selection, dest, _key = self._plain(capsule_root, signer, client)
        # The manifest put itself is a plain put on this double.
        result = export_batch(selection, dest, signer, worm=_worm())

        assert len(result.unlocked) == 1
        assert result.manifest.worm is None

    def test_altered_object_is_not_locked(self, capsule_root: Path, signer) -> None:
        client = _LockingS3Client()
        selection, dest, key = self._plain(capsule_root, signer, client)
        client.objects[key] = b"not the member"
        result = export_batch(selection, dest, signer, worm=_worm())

        assert len(result.unlocked) == 1
        assert key not in client.retention

    @pytest.mark.parametrize("answer", ["no-lock", "governance", "shorter", "read-failed"])
    def test_accepted_request_without_a_confirmed_lock_is_refused(
        self, capsule_root: Path, signer, answer: str
    ) -> None:
        soon = datetime.now(timezone.utc) + timedelta(days=1)
        far = datetime.now(timezone.utc) + timedelta(days=900)

        class Unconfirming(_LockingS3Client):
            def get_object_retention(
                self, *, Bucket: str, Key: str, VersionId: str | None = None
            ) -> dict[str, object]:
                if answer == "read-failed":
                    raise RuntimeError("SlowDown")
                held = {
                    "no-lock": {},
                    "governance": {"Mode": "GOVERNANCE", "RetainUntilDate": far},
                    "shorter": {"Mode": "COMPLIANCE", "RetainUntilDate": soon},
                }[answer]
                return {"Retention": held}

        client = Unconfirming()
        _selection_, dest, key = self._plain(capsule_root, signer, client)
        content_hash = "sha256:" + key.rsplit("/", 1)[-1]

        # Asked of the blob alone: the locked manifest put would refuse on this double too.
        with pytest.raises(WormLockUnverifiedError):
            dest.lock_blob(content_hash)

    @pytest.mark.parametrize("args_worm", ["new-blob", "existing-blob"])
    def test_cli_reports_an_unconfirmed_lock_as_resumable(
        self,
        capsule_root: Path,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        args_worm: str,
    ) -> None:
        class Unconfirming(_LockingS3Client):
            def get_object_retention(
                self, *, Bucket: str, Key: str, VersionId: str | None = None
            ) -> dict[str, object]:
                raise RuntimeError("SlowDown")

        client = Unconfirming()
        dest = S3Destination("audit-bucket", "", "s3://audit-bucket", client=client)
        monkeypatch.setattr(
            "novafabric.export_blob.destinations.resolve_destination", lambda *a, **k: dest
        )
        capsule = make_capsule(capsule_root, "run-a")
        priv, _pub = generate_keypair(tmp_path / "keys")
        args = [
            "export-blob", "--dest", "s3://audit-bucket", "-c", str(capsule), "--key", str(priv),
        ]
        runner = CliRunner()
        if args_worm == "existing-blob":
            assert runner.invoke(app, args).exit_code == 0

        result = runner.invoke(app, [*args, "--worm"])

        assert result.exit_code == 1, result.output
        assert isinstance(result.exception, SystemExit), result.exception
        assert "Export failed (resumable" in result.output
        assert "compliance until" not in result.output
