"""Archive state of integrations/airflow: what may be claimed as persisted."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parent.parent / "integrations" / "airflow" / "src"
sys.path.insert(0, str(SRC))

from novafabric_airflow import archive  # noqa: E402

RUN_ID = "01MAHV03GR9WB4G9YZR1YXFRFF"


def _capsule(root: Path) -> Path:
    capsule = root / "attempt" / RUN_ID
    (capsule / "outputs").mkdir(parents=True)
    (capsule / "capsule.yaml").write_text(f"run_id: {RUN_ID}\n", encoding="utf-8")
    (capsule / "outputs" / "out.txt").write_text("a", encoding="utf-8")
    return capsule


def _reference(capsule: Path, root: Path) -> dict[str, object]:
    state, digest = archive.persist(str(capsule), str(root))
    return {"capsule_dir": str(capsule), "archive": state, "capsule_digest": digest}


def test_persisted_capsule_is_archived_and_confirmed(tmp_path: Path) -> None:
    reference = _reference(_capsule(tmp_path), tmp_path)
    assert reference["archive"] == archive.ARCHIVED
    assert str(reference["capsule_digest"]).startswith("sha256:")
    assert archive.confirm(reference, str(tmp_path)) == archive.ARCHIVED


def test_storage_failure_at_capture_reads_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _capsule(tmp_path)

    def full_disk(_fd: int) -> None:
        raise OSError("no space left on device")

    monkeypatch.setattr(archive.os, "fsync", full_disk)
    assert archive.persist(str(capsule), str(tmp_path)) == (archive.UNKNOWN, None)


def test_nothing_to_persist_reads_unknown(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    outside = _capsule(tmp_path / "elsewhere")
    for path in (str(root / "gone"), str(outside), str(root), ""):
        assert archive.persist(path, str(root)) == (archive.UNKNOWN, None)


@pytest.mark.parametrize("damage", ["edited", "partial", "lost", "link", "wrong_root"])
def test_damage_after_capture_reads_unknown(tmp_path: Path, damage: str) -> None:
    capsule = _capsule(tmp_path)
    reference = _reference(capsule, tmp_path)
    if damage == "edited":
        (capsule / "outputs" / "out.txt").write_text("b", encoding="utf-8")
    elif damage == "partial":
        (capsule / "outputs" / "out.txt").unlink()
    elif damage == "lost":
        shutil.rmtree(capsule)
    elif damage == "link":
        (capsule / "link").symlink_to(tmp_path)
    root = tmp_path / "other" if damage == "wrong_root" else tmp_path
    assert archive.confirm(reference, str(root)) == archive.UNKNOWN


@pytest.mark.parametrize(
    "change",
    [
        {"archive": archive.UNKNOWN},
        {"archive": None},
        {"capsule_digest": None},
        {"capsule_digest": "sha256:" + "0" * 64},
        {"capsule_dir": None},
    ],
)
def test_a_reference_that_claims_less_is_never_upgraded(
    tmp_path: Path, change: dict[str, object]
) -> None:
    reference = {**_reference(_capsule(tmp_path), tmp_path), **change}
    assert archive.confirm(reference, str(tmp_path)) == archive.UNKNOWN


def test_no_reference_after_a_killed_worker_reads_unknown(tmp_path: Path) -> None:
    assert archive.confirm(None, str(tmp_path)) == archive.UNKNOWN
