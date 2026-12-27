"""How an export command writes its output file.

A default or derived name is inside (or beside) a capsule, which may come from someone
else: a link or hard link there is replaced and never written through. A path typed with
``--output`` is written as ``open()`` writes it, so the file keeps who may read it. The
output is built first: a failure before the write leaves the earlier file as it was.
"""

from __future__ import annotations

import os
import stat
import struct
import sys
import zipfile
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric._safe_path import publish_bytes, publishing_file
from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.cli.main import app
from novafabric.compliance.export.prov_n import prov_json_to_prov_n
from novafabric.viewer.html import _write_page

runner = CliRunner()

#: Command, the default file it writes, and whether that file is beside the capsule.
DEFAULTS: dict[str, tuple[list[str], str, bool]] = {
    "prov-json": (["lineage", "export-prov"], "prov.json", False),
    "prov-n": (["lineage", "export-prov", "--format", "prov-n"], "prov.provn", False),
    "system-card": (["export-system-card"], "system-card.intoto.json", False),
    "hipaa-proof": (["export-hipaa-proof"], "hipaa-proof.json", False),
    "aibom": (["export-aibom"], "aibom.json", False),
    "html": (["export", "--html"], ".html", True),
}


def _capture(tmp_path: Path, *arguments: str) -> Path:
    orch = CaptureOrchestrator(base_dir=tmp_path / "runs")
    return orch.run(command=[sys.executable, "-c", "pass", *arguments]).capsule_dir


_ACL = "system.posix_acl_access"


def _set_acl(path: Path) -> bytes:
    """Give *path* an ACL with one named user; return it as the kernel stores it."""
    if not hasattr(os, "setxattr"):
        pytest.skip("no extended attributes here")
    unused = 0xFFFFFFFF
    entries = [
        (0x01, 6, unused),  # owner
        (0x02, 4, 65534),  # one named user
        (0x04, 0, unused),  # owning group
        (0x10, 4, unused),  # mask
        (0x20, 0, unused),  # others
    ]
    value = struct.pack("<I", 2) + b"".join(struct.pack("<HHI", *e) for e in entries)
    try:
        os.setxattr(path, _ACL, value)
    except OSError:
        pytest.skip("this file system or user namespace takes no POSIX ACL")
    return os.getxattr(path, _ACL)


def _access(path: Path) -> tuple[int, int, int, int, int]:
    """Who may read the file, and which file it is."""
    s = path.stat()
    return (s.st_ino, s.st_uid, s.st_gid, stat.S_IMODE(s.st_mode), s.st_nlink)


def _shared(path: Path) -> None:
    """An earlier export its owner shares: mode, another group where there is one, a link."""
    path.write_bytes(b"earlier, and longer than the next output")
    others = [g for g in os.getgroups() if g != os.getegid()]
    if others:
        os.chown(path, -1, others[0])
    path.chmod(0o640)
    os.link(path, path.with_name(f"{path.name}.kept"))


def _default_path(capsule: Path, name: str, beside: bool) -> Path:
    return capsule.parent / f"{capsule.name}{name}" if beside else capsule / name


@pytest.mark.parametrize("kind", ["symlink", "hardlink"])
@pytest.mark.parametrize("export", sorted(DEFAULTS))
def test_a_default_name_is_never_written_through(
    export: str, kind: str, tmp_path: Path
) -> None:
    command, name, beside = DEFAULTS[export]
    capsule = _capture(tmp_path)
    victim = tmp_path / "victim"
    victim.write_text("kept", encoding="utf-8")
    planted = _default_path(capsule, name, beside)
    if kind == "symlink":
        planted.symlink_to(victim)
    else:
        os.link(victim, planted)

    result = runner.invoke(app, [*command, str(capsule)])

    assert victim.read_text(encoding="utf-8") == "kept"
    if export == "aibom" and kind == "symlink":
        assert result.exit_code != 0 and planted.is_symlink()
    else:
        assert result.exit_code == 0, result.output
        assert not planted.is_symlink() and planted.stat().st_size > len("kept")


@pytest.mark.parametrize("export", sorted(set(DEFAULTS) - {"aibom"}))
def test_a_linked_output_the_user_named_is_followed(export: str, tmp_path: Path) -> None:
    command, _, _ = DEFAULTS[export]
    capsule = _capture(tmp_path)
    target = tmp_path / "real"
    target.write_text("earlier", encoding="utf-8")
    link = tmp_path / "latest"
    link.symlink_to(target)

    result = runner.invoke(app, [*command, str(capsule), "--output", str(link)])

    assert result.exit_code == 0, result.output
    assert link.is_symlink()
    assert target.read_text(encoding="utf-8") != "earlier"


@pytest.mark.parametrize("export", sorted(set(DEFAULTS) - {"html"}))
def test_a_named_file_keeps_its_access(export: str, tmp_path: Path) -> None:
    command, _, _ = DEFAULTS[export]
    capsule = _capture(tmp_path)
    out = tmp_path / "out"
    _shared(out)
    before = _access(out)

    result = runner.invoke(app, [*command, str(capsule), "--output", str(out)])

    assert result.exit_code == 0, result.output
    assert _access(out) == before
    assert not out.read_bytes().startswith(b"earlier")
    assert (tmp_path / "out.kept").read_bytes() == out.read_bytes()


def test_prov_n_exports_an_argument_that_is_not_utf8(tmp_path: Path) -> None:
    capsule = _capture(tmp_path, "caf\udce9")  # the byte 0xE9, as Python reads it
    out = tmp_path / "prov.provn"

    result = runner.invoke(
        app, ["lineage", "export-prov", str(capsule), "--format", "prov-n", "-o", str(out)]
    )

    assert result.exit_code == 0, result.output
    text = out.read_bytes().decode("utf-8")
    assert "caf\\\\udce9" in text  # an escaped backslash, then udce9
    assert text.endswith("endDocument\n")


def test_prov_n_spells_every_surrogate() -> None:
    doc = {"entity": {"nf:a": {"nf:filename": "x\ud800y\udfffz"}}}

    text = prov_json_to_prov_n(doc)

    text.encode("utf-8")
    assert 'nf:filename="x\\\\ud800y\\\\udfffz"' in text


@pytest.mark.parametrize("chosen", [True, False])
def test_the_file_stays_the_same_file(chosen: bool, tmp_path: Path) -> None:
    out = tmp_path / "out"
    out.write_bytes(b"earlier, and longer than the next output")
    out.chmod(0o640)
    acl = _set_acl(out)
    before = _access(out)

    publish_bytes(out, b"new", chosen=chosen)

    assert out.read_bytes() == b"new"
    assert (_access(out), os.getxattr(out, _ACL)) == (before, acl)


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0, reason="root ignores permissions"
)
@pytest.mark.parametrize("chosen", [True, False])
def test_a_read_only_file_is_refused(chosen: bool, tmp_path: Path) -> None:
    out = tmp_path / "out"
    out.write_bytes(b"earlier")
    out.chmod(0o400)

    with pytest.raises(PermissionError):
        publish_bytes(out, b"new", chosen=chosen)

    assert out.read_bytes() == b"earlier"


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0, reason="root ignores permissions"
)
@pytest.mark.parametrize("chosen", [True, False])
def test_a_writable_file_in_a_read_only_folder_is_written(chosen: bool, tmp_path: Path) -> None:
    folder = tmp_path / "folder"
    folder.mkdir()
    out = folder / "out"
    out.write_bytes(b"earlier")
    folder.chmod(0o500)
    try:
        publish_bytes(out, b"new", chosen=chosen)
    finally:
        folder.chmod(0o700)

    assert out.read_bytes() == b"new"


@pytest.mark.parametrize(("there", "expected"), [(0o600, 0o600), (0o666, 0o644), (None, 0o644)])
def test_a_new_file_is_no_wider_than_the_umask_or_what_was_there(
    there: int | None, expected: int, tmp_path: Path
) -> None:
    out = tmp_path / "out"
    if there is not None:
        victim = tmp_path / "victim"
        victim.write_bytes(b"kept")
        victim.chmod(there)
        os.link(victim, out)
    previous = os.umask(0o022)
    try:
        publish_bytes(out, b"new", chosen=False)
    finally:
        os.umask(previous)

    assert out.read_bytes() == b"new"
    assert (stat.S_IMODE(out.stat().st_mode), out.stat().st_nlink) == (expected, 1)


@pytest.mark.parametrize("chosen", [True, False])
def test_a_failure_while_building_leaves_the_file(chosen: bool, tmp_path: Path) -> None:
    out = tmp_path / "out"
    out.write_bytes(b"earlier")

    with pytest.raises(RuntimeError), publishing_file(out, chosen=chosen) as handle:
        handle.write(b"half")
        raise RuntimeError("the build failed")

    assert out.read_bytes() == b"earlier"
    assert [p.name for p in tmp_path.iterdir()] == ["out"]


def test_a_device_the_user_named_is_written_to_and_stays() -> None:
    publish_bytes(Path(os.devnull), b"new", chosen=True)

    assert stat.S_ISCHR(os.stat(os.devnull).st_mode)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no named pipes here")
def test_a_pipe_at_a_default_name_is_replaced_without_waiting(tmp_path: Path) -> None:
    out = tmp_path / "prov.json"
    os.mkfifo(out)

    publish_bytes(out, b"new", chosen=False)

    assert out.read_bytes() == b"new"


def test_no_folder_is_made_behind_a_dangling_link(tmp_path: Path) -> None:
    link = tmp_path / "latest"
    link.symlink_to(tmp_path / "missing" / "deeper" / "file")

    with pytest.raises(FileNotFoundError):
        publish_bytes(link, b"new", chosen=True)

    assert link.is_symlink() and not (tmp_path / "missing").exists()


def test_a_default_page_with_a_second_name_is_replaced(tmp_path: Path) -> None:
    victim = tmp_path / "victim"
    victim.write_bytes(b"kept")
    victim.chmod(0o600)
    out = tmp_path / "page.html"
    os.link(victim, out)

    _write_page(out, "new", chosen=False)

    assert (victim.read_bytes(), out.read_bytes()) == (b"kept", b"new")
    assert stat.S_IMODE(out.stat().st_mode) == 0o600


@pytest.mark.parametrize("slashes", [0, 1, 2, 3])
def test_prov_n_tells_a_surrogate_from_text_spelled_like_it(slashes: int) -> None:
    def _spelled(value: str) -> str:
        return prov_json_to_prov_n({"entity": {"nf:a": {"nf:filename": value}}})

    surrogate = "\\" * slashes + "\udce9"
    text = "\\" * slashes + "\\udce9"
    fewer = "\\" * max(slashes - 1, 0) + "\\udce9"

    assert _spelled(surrogate) != _spelled(text)
    assert _spelled(surrogate) != _spelled(fewer)


def _archive(archive: str, capsule: Path, folder: Path) -> tuple[list[str], Path]:
    """The command that writes *archive* into *folder*, and the file it writes."""
    if archive == "rocrate":
        out = folder / "crate.zip"
        return ["export-rocrate", str(capsule), "--output", str(out)], out
    out = folder / f"{capsule.name}-bag.zip"
    bagit = ["export-examiner", "bagit", capsule.name, "--data-dir", str(capsule)]
    return [*bagit, "--output-dir", str(folder)], out


def test_a_linked_crate_the_user_named_is_followed(tmp_path: Path) -> None:
    command, out = _archive("rocrate", _capture(tmp_path), tmp_path)
    target = tmp_path / "real.zip"
    target.write_bytes(b"earlier")
    out.symlink_to(target)

    result = runner.invoke(app, command)

    assert result.exit_code == 0, result.output
    assert out.is_symlink()
    assert target.read_bytes().startswith(b"PK")


@pytest.mark.parametrize("archive", ["rocrate", "bagit"])
def test_a_replaced_archive_is_the_same_file(archive: str, tmp_path: Path) -> None:
    command, out = _archive(archive, _capture(tmp_path), tmp_path)
    out.write_bytes(b"earlier")
    out.chmod(0o640)
    before = _access(out)

    result = runner.invoke(app, command)

    assert result.exit_code == 0, result.output
    assert out.read_bytes().startswith(b"PK")
    assert _access(out) == before


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0, reason="root writes a read-only file"
)
@pytest.mark.parametrize(
    ("archive", "linked"), [("rocrate", False), ("rocrate", True), ("bagit", False)]
)
def test_a_read_only_archive_is_not_overwritten(
    archive: str, linked: bool, tmp_path: Path
) -> None:
    command, out = _archive(archive, _capture(tmp_path), tmp_path)
    held = tmp_path / "real.zip" if linked else out
    held.write_bytes(b"earlier")
    held.chmod(0o400)
    if linked:
        out.symlink_to(held)

    result = runner.invoke(app, command)

    assert result.exit_code != 0
    assert held.read_bytes() == b"earlier"


@pytest.mark.parametrize("kind", ["symlink", "hardlink"])
def test_a_default_crate_name_is_never_written_through(kind: str, tmp_path: Path) -> None:
    capsule = _capture(tmp_path)
    victim = tmp_path / "victim"
    victim.write_text("kept", encoding="utf-8")
    planted = _default_path(capsule, ".rocrate.zip", beside=True)
    if kind == "symlink":
        planted.symlink_to(victim)
    else:
        os.link(victim, planted)

    result = runner.invoke(app, ["export-rocrate", str(capsule)])

    assert result.exit_code == 0, result.output
    assert victim.read_text(encoding="utf-8") == "kept"
    assert not planted.is_symlink() and planted.read_bytes().startswith(b"PK")


def test_a_default_crate_name_that_links_into_the_capsule_leaves_no_file_out(
    tmp_path: Path,
) -> None:
    capsule = _capture(tmp_path)
    planted = _default_path(capsule, ".rocrate.zip", beside=True)
    planted.symlink_to(capsule / "capsule.yaml")

    result = runner.invoke(app, ["export-rocrate", str(capsule)])

    assert result.exit_code == 0, result.output
    with zipfile.ZipFile(planted) as crate:
        assert "capsule.yaml" in crate.namelist()


@pytest.mark.parametrize("kind", ["symlink", "hardlink"])
def test_a_bag_name_is_never_written_through(kind: str, tmp_path: Path) -> None:
    command, out = _archive("bagit", _capture(tmp_path), tmp_path)
    victim = tmp_path / "victim"
    victim.write_text("kept", encoding="utf-8")
    if kind == "symlink":
        out.symlink_to(victim)
    else:
        os.link(victim, out)

    result = runner.invoke(app, command)

    assert result.exit_code == 0, result.output
    assert victim.read_text(encoding="utf-8") == "kept"
    assert not out.is_symlink() and out.read_bytes().startswith(b"PK")


@pytest.mark.parametrize("chosen", [True, False])
def test_an_existing_file_is_opened_with_the_create_flag(
    chosen: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``fs.protected_regular`` refuses another user's file only on an ``O_CREAT`` open."""
    target = tmp_path / "out.json"
    target.write_bytes(b"old")
    real_open = os.open
    seen: list[int] = []

    def record(path: str, flags: int, *args: int, **kwargs: int) -> int:
        if os.fspath(path) == str(target):
            seen.append(flags)
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", record)
    publish_bytes(target, b"new", chosen=chosen)
    assert seen and all(flags & os.O_CREAT for flags in seen)
    assert target.read_bytes() == b"new"
