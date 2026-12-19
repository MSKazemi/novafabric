"""A ``file:`` destination names an absolute local directory, or is refused."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

from export_blob.helpers import make_capsule
from novafabric.cli.main import app
from novafabric.export_blob import destinations
from novafabric.export_blob.destinations import (
    DestinationError,
    LocalDirDestination,
    resolve_destination,
)
from novafabric.export_blob.models import MANIFEST_FILENAME
from novafabric.export_blob.service import VerifyStatus, verify_export_manifest


def _local(dest: str) -> LocalDirDestination:
    resolved = resolve_destination(dest)
    assert isinstance(resolved, LocalDirDestination)
    return resolved


@pytest.mark.parametrize(
    ("uri", "path"),
    [
        ("file:///srv/out", "/srv/out"),
        ("file:/srv/out", "/srv/out"),
        ("FILE:///srv/out", "/srv/out"),
        ("file://localhost/srv/out", "/srv/out"),
        ("file://LocalHost/srv/out", "/srv/out"),
        ("file:///srv/my%20out/%23q%3F/50%25", "/srv/my out/#q?/50%"),
        ("file:///srv/caf%C3%A9", "/srv/café"),
    ],
)
def test_a_file_uri_is_its_absolute_path(uri: str, path: str) -> None:
    resolved = _local(uri)

    assert resolved.root == Path(path)
    assert resolved.uri == path


@pytest.mark.parametrize(
    ("uri", "why"),
    [
        ("file://otherhost/srv/out", "host"),
        ("file://srv/out", "host"),
        ("file://localhost:80/srv/out", "host"),
        ("file:out", "absolute path"),
        ("file:./out", "absolute path"),
        ("file:", "absolute path"),
        ("file://", "absolute path"),
        ("file://localhost", "absolute path"),
        ("file:///srv/out?x=1", "percent-encode"),
        ("file:///srv/out#frag", "percent-encode"),
        ("file:///srv/out%00", "NUL"),
    ],
)
def test_an_unusable_file_uri_is_refused(uri: str, why: str) -> None:
    with pytest.raises(DestinationError, match=why):
        resolve_destination(uri)


@pytest.mark.parametrize("dest", ["out", "./file:out", "files/out", "/srv/a%20b#c?d"])
def test_a_plain_path_is_taken_as_written(dest: str) -> None:
    resolved = _local(dest)

    assert resolved.root == Path(dest)
    assert resolved.uri == dest


def test_export_blob_writes_where_the_file_uri_points_and_verifies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    capsule = make_capsule(tmp_path / "runs", "01FILEURI00000000000000001")
    out = tmp_path / "out dir"
    key = tmp_path / "key.pem"
    from novafabric.evidence.signing import ensure_signing_key

    ensure_signing_key(key)

    result = CliRunner().invoke(
        app,
        ["export-blob", "--dest", out.as_uri(), "-c", str(capsule), "--key", str(key)],
    )

    assert result.exit_code == 0, result.output
    assert (out / MANIFEST_FILENAME).is_file()
    assert list(work.iterdir()) == []


def test_export_blob_refuses_a_remote_file_uri(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    capsule = make_capsule(tmp_path / "runs", "01FILEURI00000000000000001")

    result = CliRunner().invoke(
        app, ["export-blob", "--dest", "file://otherhost/out", "-c", str(capsule)]
    )

    assert result.exit_code == 1, result.output
    assert "host" in result.output
    assert [p.name for p in tmp_path.iterdir()] == ["runs"]


@pytest.mark.parametrize(
    "uri",
    ["file:///srv/%2e%2e/etc", "file:///srv/../etc", "file:/srv/%2E./etc", "file:///srv/a%2Fb"],
)
def test_a_file_uri_with_a_dot_dot_or_an_encoded_slash_is_refused(uri: str) -> None:
    with pytest.raises(DestinationError, match=r"\.\.|%2F"):
        resolve_destination(uri)


def _export(tmp_path: Path, dest: str) -> Path:
    """Export one capsule to *dest*; return the public key that checks the manifest."""
    from novafabric.evidence.signing import ensure_signing_key

    capsule = make_capsule(tmp_path / "runs", "01FILEURI00000000000000001")
    key, public = tmp_path / "key.pem", tmp_path / "pub.pem"
    ensure_signing_key(key)
    args = ["export-blob", "--dest", dest, "-c", str(capsule), "--key", str(key)]
    result = CliRunner().invoke(app, [*args, "--public-key-out", str(public)])
    assert result.exit_code == 0, result.output
    return public


def test_a_manifest_that_recorded_a_relative_file_directory_still_verifies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """0.115.0 took ``file:///x`` for the relative directory ``file:/x`` and recorded the URI."""
    monkeypatch.chdir(tmp_path)
    with monkeypatch.context() as as_0115:
        as_0115.setattr(destinations, "_file_uri_path", lambda uri: uri)
        public = _export(tmp_path, "file:///srv/out")
    manifest = tmp_path / "file:" / "srv" / "out" / MANIFEST_FILENAME
    assert json.loads(manifest.read_text())["dest"] == "file:///srv/out"
    (tmp_path / "elsewhere").mkdir()
    monkeypatch.chdir(tmp_path / "elsewhere")

    report = verify_export_manifest(manifest, public.read_bytes())

    assert report.status is VerifyStatus.VALID, report.problems


def test_verify_does_not_follow_a_recorded_path_with_dot_dot(tmp_path: Path) -> None:
    (tmp_path / "a").mkdir()
    public = _export(tmp_path, f"{tmp_path}/a/../out")
    out = tmp_path / "out"
    assert verify_export_manifest(out / MANIFEST_FILENAME, public.read_bytes()).status is (
        VerifyStatus.VALID
    )
    moved = tmp_path / "moved"
    moved.mkdir()
    shutil.copy(out / MANIFEST_FILENAME, moved)

    report = verify_export_manifest(moved / MANIFEST_FILENAME, public.read_bytes())

    assert report.status is VerifyStatus.INCOMPLETE
    assert f"looked in {moved}" in report.problems[0]
