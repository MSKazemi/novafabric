"""Archive state of integrations/airflow: what may be claimed as persisted."""

from __future__ import annotations

import os
import shutil
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parent.parent / "integrations" / "airflow" / "src"
sys.path.insert(0, str(SRC))

from novafabric_airflow import archive, evidence  # noqa: E402

RUN_ID = "01MAHV03GR9WB4G9YZR1YXFRFF"


@pytest.fixture(autouse=True)
def _durable_storage(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The temporary directory may itself be on tmpfs or in a container."""
    _mounts(monkeypatch, tmp_path, "/", "ext4")


def _mounts(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *points_and_types: str,
    sources: dict[str, str] | None = None,
) -> None:
    """A mount table; *sources* says which directory of its file system a mount shows."""
    table = tmp_path.with_name(tmp_path.name + "-mountinfo")
    pairs = zip(points_and_types[::2], points_and_types[1::2], strict=True)
    table.write_text("".join(
        f"{n} 1 8:{n} {(sources or {}).get(point, '/')} {point} rw shared:1 - {kind} src rw\n"
        for n, (point, kind) in enumerate(pairs)
    ), encoding="utf-8")
    monkeypatch.setattr(archive, "_MOUNTS", table)


def _bind(tmp_path: Path, source: str) -> None:
    """Add a bind mount of the directory *source* of a disk onto the capsule root."""
    with archive._MOUNTS.open("a", encoding="utf-8") as table:
        table.write(f"9 1 8:9 {source} {tmp_path} rw shared:1 - ext4 src rw\n")


def _capsule(root: Path) -> Path:
    capsule = root / "attempt" / RUN_ID
    (capsule / "outputs").mkdir(parents=True)
    (capsule / "capsule.yaml").write_text(f"run_id: {RUN_ID}\n", encoding="utf-8")
    (capsule / "outputs" / "out.txt").write_text("a", encoding="utf-8")
    return capsule


def _reference(capsule: Path, root: Path) -> dict[str, object]:
    state, digest = archive.persist(str(capsule), str(root), durable_root=True)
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
    assert archive.persist(str(capsule), str(tmp_path), durable_root=True) == (
        archive.UNKNOWN, None)


def _watch_reads(monkeypatch: pytest.MonkeyPatch, seen: list[tuple[str, str]]) -> None:
    """Record every request to drop cached pages, and every read-back, in order."""
    digest = archive.capsule_digest

    def drop(descriptor: int, offset: int, length: int, advice: int) -> None:
        assert (offset, length, advice) == (0, 0, os.POSIX_FADV_DONTNEED)
        seen.append(("drop", os.path.basename(os.readlink(f"/proc/self/fd/{descriptor}"))))

    def read(capsule: Path) -> str:
        seen.append(("read", capsule.name))
        return digest(capsule)

    monkeypatch.setattr(archive.os, "posix_fadvise", drop, raising=False)
    monkeypatch.setattr(archive, "capsule_digest", read)


@pytest.mark.skipif(not hasattr(os, "posix_fadvise"), reason="Linux page cache advice")
def test_the_read_back_asks_storage_and_not_the_page_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _capsule(tmp_path)
    seen: list[tuple[str, str]] = []
    _watch_reads(monkeypatch, seen)
    reference = _reference(capsule, tmp_path)
    for action in (seen[:], _confirmed(reference, tmp_path, seen)):
        read = action.index(("read", RUN_ID))
        assert {("drop", "capsule.yaml"), ("drop", "out.txt")} <= set(action[:read])


def _confirmed(
    reference: dict[str, object], root: Path, seen: list[tuple[str, str]]
) -> list[tuple[str, str]]:
    seen.clear()
    assert archive.confirm(reference, str(root)) == archive.ARCHIVED
    return seen[:]


@pytest.mark.parametrize("support", ["missing", "refused"])
def test_a_system_that_cannot_drop_its_cache_still_flushes_and_reads_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, support: str
) -> None:
    def refused(*_: object) -> None:
        raise OSError("not supported here")

    if support == "missing":
        monkeypatch.delattr(archive.os, "posix_fadvise", raising=False)
    else:
        monkeypatch.setattr(archive.os, "posix_fadvise", refused, raising=False)
    reference = _reference(_capsule(tmp_path), tmp_path)
    assert reference["archive"] == archive.ARCHIVED
    assert archive.confirm(reference, str(tmp_path)) == archive.ARCHIVED


def test_nothing_to_persist_reads_unknown(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    outside = _capsule(tmp_path / "elsewhere")
    for path in (str(root / "gone"), str(outside), str(root), ""):
        assert archive.persist(path, str(root), durable_root=True) == (archive.UNKNOWN, None)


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


@pytest.mark.parametrize("kind", ["tmpfs", "ramfs", "overlay"])
def test_storage_lost_with_the_machine_is_never_archived(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    capsule = _capsule(tmp_path)
    _mounts(monkeypatch, tmp_path, "/", "ext4", str(tmp_path), kind)
    assert archive.persist(str(capsule), str(tmp_path), durable_root=True) == (
        archive.UNKNOWN, None)


def test_a_disk_nobody_declared_durable_is_never_archived(tmp_path: Path) -> None:
    # A cloud instance disk looks like any other disk from inside the worker.
    capsule = _capsule(tmp_path)
    assert archive.persist(str(capsule), str(tmp_path)) == (archive.UNKNOWN, None)


_POD = "/var/lib/kubelet/pods/1b2c3d/volumes"
_EMPTY_DIR = f"{_POD}/kubernetes.io~empty-dir/capsules"


@pytest.mark.parametrize(
    "source",
    [
        _EMPTY_DIR,
        f"{_EMPTY_DIR}/team-a",  # a subPath of it
        "/pods/1b2c3d/volumes/kubernetes.io~empty-dir/capsules",  # kubelet on its own disk
    ],
)
def test_a_kubernetes_empty_dir_on_disk_is_never_archived(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    source: str,
) -> None:
    capsule = _capsule(tmp_path)
    _mounts(
        monkeypatch, tmp_path, "/", "overlay", str(tmp_path), "ext4",
        sources={str(tmp_path): source},
    )
    assert archive.persist(str(capsule), str(tmp_path), durable_root=True) == (
        archive.UNKNOWN, None)
    assert "emptyDir" in caplog.text and "1b2c3d" not in caplog.text


@pytest.mark.parametrize(
    "source",
    [f"{_POD}/kubernetes.io~csi/pvc-1/mount", "/srv/kubernetes.io~empty-dir-copies"],
)
def test_another_volume_on_the_same_kind_of_disk_is_archived(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, source: str
) -> None:
    capsule = _capsule(tmp_path)
    _mounts(
        monkeypatch, tmp_path, "/", "overlay", str(tmp_path), "ext4",
        sources={str(tmp_path): source},
    )
    assert archive.persist(str(capsule), str(tmp_path), durable_root=True)[0] == archive.ARCHIVED


def test_with_a_list_only_a_listed_file_system_is_archived(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _capsule(tmp_path)
    shared = ("nfs4", "ceph")
    # An instance disk looks like any other ext4; only the list can leave it out.
    assert archive.persist(str(capsule), str(tmp_path), shared, durable_root=True) == (
        archive.UNKNOWN, None)
    _mounts(monkeypatch, tmp_path, "/", "ext4", str(tmp_path), "nfs4")
    state, _ = archive.persist(
        str(capsule), str(tmp_path), shared, durable_root=True
    )
    assert state == archive.ARCHIVED


@pytest.mark.parametrize(
    "kind, source", [("tmpfs", "/"), ("overlay", "/"), ("ext4", _EMPTY_DIR)]
)
def test_a_list_never_makes_lost_storage_archived(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str, source: str
) -> None:
    capsule = _capsule(tmp_path)
    _mounts(
        monkeypatch, tmp_path, "/", "ext4", str(tmp_path), kind,
        sources={str(tmp_path): source},
    )
    assert archive.persist(str(capsule), str(tmp_path), (kind,), durable_root=True) == (
        archive.UNKNOWN, None)


def test_with_a_list_an_unknown_file_system_is_not_archived(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(archive, "_MOUNTS", tmp_path / "none")
    capsule = _capsule(tmp_path)
    assert archive.persist(str(capsule), str(tmp_path), ("nfs4",), durable_root=True) == (
        archive.UNKNOWN, None)


@pytest.mark.parametrize(
    "source",
    [
        "/var/lib/kubelet/pods/u1/volumes/kubernetes.io~empty-dir/capsules",
        "/pods/u1/volumes/kubernetes.io~empty-dir/capsules",  # kubelet on its own disk
        "/var/lib/kubelet/pods/u1/volumes/kubernetes.io~empty-dir/capsules/sub",
    ],
)
def test_a_kubernetes_empty_dir_is_never_archived_even_when_declared(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, source: str
) -> None:
    capsule = _capsule(tmp_path)
    _mounts(monkeypatch, tmp_path, "/", "ext4")
    _bind(tmp_path, source)
    assert archive.persist(str(capsule), str(tmp_path), durable_root=True) == (
        archive.UNKNOWN, None)


def test_a_declared_kubernetes_persistent_volume_is_archived(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _capsule(tmp_path)
    _mounts(monkeypatch, tmp_path, "/", "ext4")
    _bind(tmp_path, "/var/lib/kubelet/pods/u1/volumes/kubernetes.io~csi/pvc-1/mount")
    assert archive.persist(str(capsule), str(tmp_path), durable_root=True)[0] == archive.ARCHIVED


def test_the_innermost_and_last_mount_decides(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "with space"
    capsule = _capsule(root)
    escaped = str(root).replace(" ", "\\040")
    durable = ("/", "overlay", escaped, "tmpfs", escaped, "nfs4", f"{escaped}-2", "tmpfs")
    _mounts(monkeypatch, tmp_path, *durable)
    assert archive.persist(str(capsule), str(root), durable_root=True)[0] == archive.ARCHIVED
    _mounts(monkeypatch, tmp_path, "/", "ext4", escaped, "tmpfs")
    assert archive.persist(str(capsule), str(root), durable_root=True)[0] == archive.UNKNOWN


def test_without_a_mount_table_the_file_system_is_not_judged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(archive, "_MOUNTS", tmp_path / "none")
    capsule = str(_capsule(tmp_path))
    assert archive.persist(capsule, str(tmp_path), durable_root=True)[0] == archive.ARCHIVED
    assert archive.persist(capsule, str(tmp_path)) == (archive.UNKNOWN, None)


def _meeting_nova(tmp_path: Path) -> str:
    """A ``nova capture`` that writes its capsule only while another one is writing too."""
    script = tmp_path / "nova"
    script.write_text(
        f"#!{sys.executable}\nimport pathlib, sys, time\n"
        "meet, name = pathlib.Path(sys.argv[-2]), sys.argv[-1]\n"
        f"capsule = pathlib.Path(sys.argv[3], {RUN_ID!r})\n"
        "(capsule / 'outputs').mkdir(parents=True)\n"
        f"(capsule / 'capsule.yaml').write_text('run_id: {RUN_ID}\\n')\n"
        "(meet / name).touch()\n"
        "end = time.monotonic() + 30\n"
        "while len(list(meet.iterdir())) < 2:\n"
        "    if time.monotonic() > end:\n"
        "        sys.exit(1)\n"
        "    time.sleep(0.01)\n"
        "(capsule / 'outputs' / 'out.txt').write_text(name)\n",
        encoding="utf-8")
    script.chmod(0o755)
    return str(script)


@pytest.mark.parametrize("failing", [None, "1"])
def test_two_tries_of_one_task_write_the_archive_at_the_same_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failing: str | None
) -> None:
    root, meet = tmp_path / "root", tmp_path / "meet"
    root.mkdir()
    meet.mkdir()
    nova = _meeting_nova(tmp_path)
    flushing = threading.Barrier(2, timeout=30)
    worker = threading.local()
    fsync = archive._fsync

    def together(path: Path) -> None:
        if not getattr(worker, "met", False):
            worker.met = True
            flushing.wait()  # neither try flushes before both have started to
        if worker.name == failing:
            raise OSError("no space left on device")
        fsync(path)

    monkeypatch.setattr(archive, "_fsync", together)

    def one_try(number: int) -> tuple[evidence.Outcome, str, str | None]:
        worker.name = str(number)
        attempt = evidence.Attempt("d", "r", "run", -1, number)
        outcome = evidence.capture([str(meet), str(number)], str(root), attempt, nova=nova)
        assert (outcome.exit_code, outcome.evidence) == (0, evidence.CAPTURED)
        assert outcome.capsule_dir is not None
        persisted = archive.persist(outcome.capsule_dir, str(root), durable_root=True)
        return (outcome, *persisted)

    with ThreadPoolExecutor(2) as pool:
        tries = list(pool.map(one_try, [1, 2]))

    assert len({outcome.capsule_dir for outcome, _, _ in tries}) == 2
    references = [
        {"capsule_dir": outcome.capsule_dir, "archive": state, "capsule_digest": digest}
        for outcome, state, digest in tries
    ]
    for number, reference in zip(("1", "2"), references, strict=True):
        kept = Path(str(reference["capsule_dir"]), "outputs", "out.txt")
        assert kept.read_text(encoding="utf-8") == number  # the other try overwrote nothing
        expected = archive.UNKNOWN if number == failing else archive.ARCHIVED
        assert reference["archive"] == expected
        assert archive.confirm(reference, str(root)) == expected
    if failing is None:
        first, second = references
        assert first["capsule_digest"] != second["capsule_digest"]
        # One try's digest never confirms the other's capsule.
        borrowed = {**first, "capsule_digest": second["capsule_digest"]}
        assert archive.confirm(borrowed, str(root)) == archive.UNKNOWN
