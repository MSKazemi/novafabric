"""Uploaded member names, and the directories they imply, are bounded."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pytest

from novafabric.serve.paths import MAX_PATH_CHARS
from novafabric.server import ingest
from novafabric.server.config import IngestConfig
from novafabric.server.errors import ValidationError

#: The depth an uploaded member may have, well above what a capsule uses.
DEPTH = 32
TOO_DEEP = "a/" * DEPTH + "f"
TOO_LONG = "/".join(["a" * 200] * 21)


def _zip(*names: str) -> zipfile.ZipFile:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        for name in names:
            zf.writestr(name, b"x")
    return zipfile.ZipFile(buffer)


def _assert_refused(exc: ValidationError) -> None:
    assert exc.code == "zip_guard_violation"
    assert exc.details["reason"] == ingest.REASON_UNSAFE_MEMBER_NAME
    assert exc.details["observed"] > exc.details["limit"]
    # The refusal does not send the oversized name back.
    assert len(str(exc)) < 500
    assert len(exc.details["member"]) <= 200


@pytest.mark.parametrize("name", [TOO_DEEP, TOO_LONG, TOO_DEEP + "/"])
def test_the_precheck_refuses_an_oversized_name(name: str) -> None:
    with _zip("capsule.yaml", name) as zf, pytest.raises(ValidationError) as caught:
        ingest.precheck_central_directory(zf, IngestConfig())
    _assert_refused(caught.value)


@pytest.mark.parametrize("name", [TOO_DEEP, TOO_LONG])
def test_extraction_refuses_an_oversized_name(tmp_path: Path, name: str) -> None:
    with _zip(name) as zf, pytest.raises(ValidationError) as caught:
        ingest.extract_archive(zf, tmp_path, IngestConfig())
    _assert_refused(caught.value)
    assert not list(tmp_path.iterdir())


def test_names_at_the_limits_are_extracted(tmp_path: Path) -> None:
    deep = "d/" * (DEPTH - 1) + "f"
    wide = "/".join(["w" * 200] * 20)
    wide += "/" + "f" * (MAX_PATH_CHARS - len(wide) - 1)
    assert len(wide) == MAX_PATH_CHARS
    assert len(deep.split("/")) == DEPTH
    with _zip("capsule.yaml", deep, wide) as zf:
        ingest.precheck_central_directory(zf, IngestConfig())
    # No filesystem takes a relative name of that length under a directory.
    with _zip("capsule.yaml", deep) as zf:
        ingest.extract_archive(zf, tmp_path, IngestConfig())
    assert (tmp_path / deep).is_file()


def test_the_directories_an_archive_implies_count_against_the_entry_limit() -> None:
    limits = IngestConfig(zip_max_entries=10)
    # 3 entries, 1 + 5 + 5 = 11 directories.
    names = ["x/f", "a/b/c/d/e/f", "g/h/i/j/k/f"]
    with _zip(*names) as zf, pytest.raises(ValidationError) as caught:
        ingest.precheck_central_directory(zf, limits)
    assert caught.value.details is not None
    assert caught.value.details["reason"] == ingest.REASON_ENTRY_COUNT
    assert caught.value.details["limit"] == 10


def test_a_shared_directory_is_counted_once() -> None:
    limits = IngestConfig(zip_max_entries=10)
    # 8 directories, each named by several members or listed itself.
    names = ["a/b/c/d/e/f/g/h/1", "a/b/c/d/e/f/g/h/2", "a/b/c/", "a//b/3"]
    with _zip(*names) as zf:
        ingest.precheck_central_directory(zf, limits)


def test_no_entry_limit_means_no_directory_limit() -> None:
    with _zip("a/b/c/d/e/f/g/h/i/j/k/l/f") as zf:
        ingest.precheck_central_directory(zf, IngestConfig(zip_max_entries=0))


def test_a_directory_is_resolved_once_however_many_members_it_holds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    resolved: list[Path] = []
    real = Path.resolve

    def counting(self: Path, strict: bool = False) -> Path:
        resolved.append(self)
        return real(self, strict)

    monkeypatch.setattr(Path, "resolve", counting)
    names = [f"a/b/{i}" for i in range(20)] + [f"a/c/{i}" for i in range(20)]
    with _zip("capsule.yaml", *names) as zf:
        ingest.extract_archive(zf, tmp_path, IngestConfig())

    # The extraction root once, then one for each parent: the root, b and c.
    assert len(resolved) == 4
    assert len([p for p in tmp_path.rglob("*") if p.is_file()]) == 41


@pytest.mark.parametrize("escape", ["../outside", "../root-beside/f"])
def test_a_parent_outside_the_root_is_still_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, escape: str
) -> None:
    # The name guard refuses these first; it is replaced to reach the second check.
    monkeypatch.setattr(ingest, "safe_member_relpath", lambda name, **_: Path(escape))
    root = tmp_path / "root"
    root.mkdir()
    with _zip("capsule.yaml") as zf, pytest.raises(ValidationError) as caught:
        ingest.extract_archive(zf, root, IngestConfig())

    assert "outside the extraction root" in str(caught.value)
    assert not list(root.iterdir())
    assert [p.name for p in tmp_path.iterdir()] == ["root"]


def test_a_directory_too_large_for_the_entry_limit_is_refused_unread(tmp_path: Path) -> None:
    limits = IngestConfig(zip_max_entries=10)
    many = tmp_path / "many.zip"
    with zipfile.ZipFile(many, "w") as zf:
        for index in range(200):
            zf.writestr(str(index), b"")
    with pytest.raises(ValidationError) as caught:
        ingest.check_directory_size(many, limits)
    assert caught.value.details is not None
    assert caught.value.details["reason"] == ingest.REASON_ENTRY_COUNT
    ingest.check_directory_size(many, IngestConfig(zip_max_entries=0))


def test_an_ordinary_archive_and_a_non_zip_pass_the_directory_check(tmp_path: Path) -> None:
    full = tmp_path / "full.zip"
    with zipfile.ZipFile(full, "w") as zf:
        for index in range(10):
            zf.writestr(f"run-0000000000000000000000/outputs/file-{index:04d}.jsonl", b"x")
    ingest.check_directory_size(full, IngestConfig(zip_max_entries=10))
    other = tmp_path / "other.zip"
    other.write_bytes(b"not a zip")
    ingest.check_directory_size(other, IngestConfig(zip_max_entries=10))
