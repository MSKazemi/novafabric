"""A ``file:`` destination names an absolute local directory, or is refused."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from export_blob.helpers import make_capsule
from novafabric.cli.main import app
from novafabric.export_blob.destinations import (
    DestinationError,
    LocalDirDestination,
    resolve_destination,
)
from novafabric.export_blob.models import MANIFEST_FILENAME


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
