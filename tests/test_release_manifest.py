# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Offline tests for ``scripts/release_manifest.py`` (issue #221, first slice).

Fixture artifacts are a few bytes each, written into ``tmp_path``: no network,
no registry, no release. Each failure class has its own exit code, and every
test asserts that code, not only "non-zero".
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[1]

_spec = importlib.util.spec_from_file_location(
    "release_manifest_script", REPO / "scripts" / "release_manifest.py"
)
assert _spec and _spec.loader
rm = importlib.util.module_from_spec(_spec)
sys.modules["release_manifest_script"] = rm
_spec.loader.exec_module(rm)

VERSION = "0.110.0"
SHA = "0123456789abcdef0123456789abcdef01234567"
IMAGE = "ghcr.io/mskazemi/novafabric@sha256:" + "ab" * 32

FIXTURE_FILES = {
    f"novafabric-{VERSION}-py3-none-any.whl": b"fake wheel bytes",
    f"novafabric-{VERSION}.tar.gz": b"fake sdist bytes",
    f"novafabric-{VERSION}.tgz": b"fake helm chart bytes",
    "novafabric-sbom.cyclonedx.json": b'{"bomFormat":"CycloneDX"}',
}


def _write_artifacts(directory: Path) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    for name, data in FIXTURE_FILES.items():
        (directory / name).write_bytes(data)
    return directory


def _generate(tmp_path: Path, *extra: str) -> tuple[int, Path]:
    dist = _write_artifacts(tmp_path / "dist")
    out = tmp_path / "release-manifest.json"
    code = rm.main(
        [
            "generate",
            "--dir",
            str(dist),
            "--version",
            VERSION,
            "--git-sha",
            SHA,
            "--tag",
            f"v{VERSION}",
            "--image",
            IMAGE,
            "--out",
            str(out),
            *extra,
        ]
    )
    return code, out


def _verify(manifest: Path, directory: Path) -> int:
    code: int = rm.main(["verify", "--manifest", str(manifest), "--dir", str(directory)])
    return code


def _verify_json(manifest: Path, directory: Path, capsys: pytest.CaptureFixture[str]) -> Any:
    capsys.readouterr()
    code = rm.main(["verify", "--manifest", str(manifest), "--dir", str(directory), "--json"])
    report = json.loads(capsys.readouterr().out)
    assert report["exit_code"] == code
    return report


def _write_manifest(path: Path, manifest: dict[str, Any]) -> Path:
    path.write_bytes(rm.canonical_bytes(manifest))
    return path


def _base_manifest() -> dict[str, Any]:
    return {
        "kind": rm.MANIFEST_KIND,
        "format_version": 1,
        "version": VERSION,
        "source": {"git_sha": SHA},
        "artifacts": [
            {
                "name": "a.whl",
                "kind": "wheel",
                "size": 3,
                "sha256": hashlib.sha256(b"abc").hexdigest(),
            }
        ],
        "images": [],
    }


# --------------------------------------------------------------------------- success


def test_generate_writes_the_documented_fields(tmp_path: Path) -> None:
    code, out = _generate(tmp_path)
    assert code == rm.EXIT_OK
    manifest = json.loads(out.read_bytes())
    assert manifest["kind"] == "novafabric-release-manifest"
    assert manifest["format_version"] == 1
    assert manifest["version"] == VERSION
    assert manifest["source"] == {"git_sha": SHA, "tag": f"v{VERSION}"}
    assert manifest["images"] == [
        {"repository": "ghcr.io/mskazemi/novafabric", "digest": "sha256:" + "ab" * 32}
    ]
    by_name = {a["name"]: a for a in manifest["artifacts"]}
    assert set(by_name) == set(FIXTURE_FILES)
    for name, data in FIXTURE_FILES.items():
        assert by_name[name]["size"] == len(data)
        assert by_name[name]["sha256"] == hashlib.sha256(data).hexdigest()
    assert by_name[f"novafabric-{VERSION}-py3-none-any.whl"]["kind"] == "wheel"
    assert by_name[f"novafabric-{VERSION}.tar.gz"]["kind"] == "sdist"
    assert by_name[f"novafabric-{VERSION}.tgz"]["kind"] == "helm-chart"
    assert by_name["novafabric-sbom.cyclonedx.json"]["kind"] == "sbom"
    assert [a["name"] for a in manifest["artifacts"]] == sorted(FIXTURE_FILES)


def test_generate_is_deterministic_and_canonical(tmp_path: Path) -> None:
    code_a, out_a = _generate(tmp_path / "a")
    code_b, out_b = _generate(tmp_path / "b")
    assert code_a == code_b == rm.EXIT_OK
    assert out_a.read_bytes() == out_b.read_bytes()
    raw = out_a.read_bytes()
    assert raw.endswith(b"\n") and raw.count(b"\n") == 1
    assert raw == rm.canonical_bytes(json.loads(raw))
    assert b"time" not in raw  # no timestamp: same inputs, same bytes


def test_verify_succeeds_on_untouched_artifacts(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _, out = _generate(tmp_path)
    assert _verify(out, tmp_path / "dist") == rm.EXIT_OK
    report = _verify_json(out, tmp_path / "dist", capsys)
    assert sorted(report["verified"]) == sorted(FIXTURE_FILES)
    assert report["mismatched"] == report["missing"] == report["extra"] == []
    # The image is named but never claimed as checked: that needs the registry.
    assert report["images_not_checked_offline"] == [IMAGE]


def test_manifest_downloaded_into_the_same_directory_is_not_an_extra(tmp_path: Path) -> None:
    _, out = _generate(tmp_path)
    inside = tmp_path / "dist" / out.name
    inside.write_bytes(out.read_bytes())
    assert _verify(inside, tmp_path / "dist") == rm.EXIT_OK


# --------------------------------------------------------------------------- failures


def test_tampered_artifact_is_a_mismatch(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _, out = _generate(tmp_path)
    target = tmp_path / "dist" / f"novafabric-{VERSION}.tgz"
    target.write_bytes(b"fake helm chart byteZ")  # same length, different content
    assert _verify(out, tmp_path / "dist") == rm.EXIT_MISMATCH
    report = _verify_json(out, tmp_path / "dist", capsys)
    assert len(report["mismatched"]) == 1
    assert report["mismatched"][0].startswith(f"novafabric-{VERSION}.tgz:")
    assert f"novafabric-{VERSION}.tgz" not in report["verified"]


def test_symlinked_artifact_is_a_mismatch_even_with_the_right_bytes(tmp_path: Path) -> None:
    _, out = _generate(tmp_path)
    name = f"novafabric-{VERSION}.tar.gz"
    real = tmp_path / "elsewhere.tar.gz"
    real.write_bytes(FIXTURE_FILES[name])
    (tmp_path / "dist" / name).unlink()
    os.symlink(real, tmp_path / "dist" / name)
    assert _verify(out, tmp_path / "dist") == rm.EXIT_MISMATCH


def test_sha256_file_refuses_a_symlink_at_open(tmp_path: Path) -> None:
    real = tmp_path / "real.bin"
    real.write_bytes(b"abc")
    link = tmp_path / "link.bin"
    os.symlink(real, link)
    with pytest.raises(rm.NotRegularFile):
        rm.sha256_file(link)
    assert rm.sha256_file(real) == (3, hashlib.sha256(b"abc").hexdigest())


def test_sha256_file_refuses_a_fifo_without_blocking(tmp_path: Path) -> None:
    fifo = tmp_path / "pipe"
    os.mkfifo(fifo)
    with pytest.raises(rm.NotRegularFile):
        rm.sha256_file(fifo)


def test_verify_refuses_a_file_swapped_for_a_symlink_after_the_directory_is_opened(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, out = _generate(tmp_path)
    name = f"novafabric-{VERSION}.tar.gz"
    victim = tmp_path / "dist" / name
    outside = tmp_path / "outside.tar.gz"
    outside.write_bytes(FIXTURE_FILES[name])  # same bytes: only the type gives it away
    real_open_directory = rm.open_directory

    def open_then_swap(path: Path) -> int:
        fd: int = real_open_directory(path)
        victim.unlink()
        os.symlink(outside, victim)
        return fd

    monkeypatch.setattr(rm, "open_directory", open_then_swap)
    assert _verify(out, tmp_path / "dist") == rm.EXIT_MISMATCH
    assert victim.is_symlink()


# --------------------------------------------------------------------------- the directory


def test_verify_refuses_a_symlinked_artifact_directory(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _, out = _generate(tmp_path)
    link = tmp_path / "dist-link"
    os.symlink(tmp_path / "dist", link)
    capsys.readouterr()
    assert _verify(out, link) == rm.EXIT_USAGE
    assert "symlink" in capsys.readouterr().err
    with pytest.raises(rm.DirectoryRefused):
        rm.verify_dir(out, link)
    # The real directory still verifies.
    assert _verify(out, tmp_path / "dist") == rm.EXIT_OK


def test_verify_refuses_a_file_given_as_the_directory(tmp_path: Path) -> None:
    _, out = _generate(tmp_path)
    assert _verify(out, out) == rm.EXIT_USAGE


def _tampered_copy(tmp_path: Path, name: str) -> Path:
    """A directory with the same file names as dist/, every file altered."""
    other = tmp_path / name
    other.mkdir()
    for artifact, data in FIXTURE_FILES.items():
        (other / artifact).write_bytes(data[:-1] + b"Z")
    return other


def _swap_on_first_member(monkeypatch: pytest.MonkeyPatch, swap: Any) -> list[bool]:
    """Run *swap* once, after the directory is open and before the first artifact is read."""
    real_open_beneath = rm.open_beneath
    done: list[bool] = []

    def swapping(dir_fd: int, relpath: str) -> int:
        if not done:
            swap()
            done.append(True)
        fd: int = real_open_beneath(dir_fd, relpath)
        return fd

    monkeypatch.setattr(rm, "open_beneath", swapping)
    return done


def test_verify_reads_the_directory_it_opened_when_the_directory_is_swapped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _, out = _generate(tmp_path)
    dist = tmp_path / "dist"
    other = _tampered_copy(tmp_path, "other")

    def swap() -> None:
        dist.rename(tmp_path / "dist-original")
        os.symlink(other, dist)

    done = _swap_on_first_member(monkeypatch, swap)
    report = _verify_json(out, dist, capsys)
    assert done == [True]
    assert dist.is_symlink()
    # Every file was read from the directory that was opened, none from `other`.
    assert report["exit_code"] == rm.EXIT_OK
    assert sorted(report["verified"]) == sorted(FIXTURE_FILES)


def test_verify_reads_the_directory_it_opened_when_a_parent_is_swapped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    parent = tmp_path / "parent"
    parent.mkdir()
    _write_artifacts(parent / "dist")
    out = tmp_path / "m.json"
    assert rm.main(_gen_args(parent / "dist", out)) == rm.EXIT_OK
    decoy_parent = tmp_path / "decoy"
    decoy_parent.mkdir()
    _tampered_copy(decoy_parent, "dist")

    def swap() -> None:
        parent.rename(tmp_path / "parent-original")
        os.symlink(decoy_parent, parent)

    done = _swap_on_first_member(monkeypatch, swap)
    assert _verify(out, parent / "dist") == rm.EXIT_OK
    assert done == [True]


def test_open_beneath_refuses_a_symlinked_intermediate_directory(tmp_path: Path) -> None:
    (tmp_path / "real").mkdir()
    (tmp_path / "real" / "f.bin").write_bytes(b"abc")
    os.symlink(tmp_path / "real", tmp_path / "link")
    dir_fd = rm.open_directory(tmp_path)
    try:
        with pytest.raises(rm.NotRegularFile):
            rm.open_beneath(dir_fd, "link/f.bin")
        with pytest.raises(rm.NotRegularFile):
            rm.open_beneath(dir_fd, "real/f.bin/x")  # a file used as a directory
        size, digest = rm.hash_fd(rm.open_beneath(dir_fd, "real/f.bin"), "real/f.bin")
        assert (size, digest) == (3, hashlib.sha256(b"abc").hexdigest())
    finally:
        os.close(dir_fd)


@pytest.mark.parametrize(
    "relpath", ["", "/etc/passwd", "../x", "a/../b", "./a", "a//b", "a/", "a\\b"]
)
def test_open_beneath_refuses_unsafe_paths(tmp_path: Path, relpath: str) -> None:
    dir_fd = rm.open_directory(tmp_path)
    try:
        with pytest.raises(rm.UnsafePath):
            rm.open_beneath(dir_fd, relpath)
    finally:
        os.close(dir_fd)


def test_hash_fd_refuses_a_directory_descriptor(tmp_path: Path) -> None:
    (tmp_path / "sub").mkdir()
    fd = os.open(tmp_path / "sub", os.O_RDONLY)
    with pytest.raises(rm.NotRegularFile):
        rm.hash_fd(fd, "sub")


def _swap_before_open(monkeypatch: pytest.MonkeyPatch, victim: str, swap: Any) -> list[bool]:
    """Run *swap* once, after generate's type check and just before *victim* is opened.

    This is the race the open-time check closes: the listing and the ``lstat``
    say "regular file", and by the time the file is opened it is something else.
    """
    real_open_beneath = rm.open_beneath
    done: list[bool] = []

    def swapping(dir_fd: int, relpath: str) -> int:
        if not done and relpath == victim:
            swap()
            done.append(True)
        fd: int = real_open_beneath(dir_fd, relpath)
        return fd

    monkeypatch.setattr(rm, "open_beneath", swapping)
    return done


def test_generate_refuses_a_file_swapped_for_a_symlink_after_the_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dist = _write_artifacts(tmp_path / "dist")
    name = f"novafabric-{VERSION}.tgz"
    outside = tmp_path / "outside.tgz"
    outside.write_bytes(FIXTURE_FILES[name])  # same bytes: only the type gives it away

    def swap() -> None:
        (dist / name).unlink()
        os.symlink(outside, dist / name)

    swapped = _swap_before_open(monkeypatch, name, swap)
    out = tmp_path / "m.json"
    assert rm.main(_gen_args(dist, out)) == rm.EXIT_REFUSED
    assert swapped == [True]
    assert not out.exists()


def test_generate_refuses_a_file_swapped_for_a_fifo_after_the_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dist = _write_artifacts(tmp_path / "dist")
    name = f"novafabric-{VERSION}.tgz"

    def swap() -> None:
        (dist / name).unlink()
        os.mkfifo(dist / name)

    swapped = _swap_before_open(monkeypatch, name, swap)
    out = tmp_path / "m.json"
    # O_NONBLOCK on the open and fstat on the descriptor: refused, never blocks.
    assert rm.main(_gen_args(dist, out)) == rm.EXIT_REFUSED
    assert swapped == [True]
    assert not out.exists()


def test_generate_refuses_a_fifo_in_the_artifact_dir(tmp_path: Path) -> None:
    dist = _write_artifacts(tmp_path / "dist")
    os.mkfifo(dist / "pipe")
    out = tmp_path / "m.json"
    assert rm.main(_gen_args(dist, out)) == rm.EXIT_REFUSED
    assert not out.exists()


def test_generate_refuses_a_symlinked_artifact_directory(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    dist = _write_artifacts(tmp_path / "dist")
    link = tmp_path / "dist-link"
    os.symlink(dist, link)
    out = tmp_path / "m.json"
    assert rm.main(_gen_args(link, out)) == rm.EXIT_REFUSED
    assert "symlink" in capsys.readouterr().err
    assert not out.exists()


def test_generate_inventories_the_directory_it_opened_when_a_parent_is_swapped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A parent of --dir replaced by a symlink mid-run: the opened directory is still read."""
    parent = tmp_path / "parent"
    parent.mkdir()
    _write_artifacts(parent / "dist")
    decoy_parent = tmp_path / "decoy"
    decoy_parent.mkdir()
    _tampered_copy(decoy_parent, "dist")

    def swap() -> None:
        parent.rename(tmp_path / "parent-original")
        os.symlink(decoy_parent, parent)

    done = _swap_on_first_member(monkeypatch, swap)
    out = tmp_path / "m.json"
    assert rm.main(_gen_args(parent / "dist", out)) == rm.EXIT_OK
    assert done == [True]
    by_name = {a["name"]: a for a in json.loads(out.read_bytes())["artifacts"]}
    for name, data in FIXTURE_FILES.items():
        assert by_name[name]["sha256"] == hashlib.sha256(data).hexdigest()


def test_generate_inventories_the_directory_it_opened_when_the_directory_is_swapped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dist = _write_artifacts(tmp_path / "dist")
    other = _tampered_copy(tmp_path, "other")

    def swap() -> None:
        dist.rename(tmp_path / "dist-original")
        os.symlink(other, dist)

    done = _swap_on_first_member(monkeypatch, swap)
    out = tmp_path / "m.json"
    assert rm.main(_gen_args(dist, out)) == rm.EXIT_OK
    assert done == [True]
    assert dist.is_symlink()
    by_name = {a["name"]: a for a in json.loads(out.read_bytes())["artifacts"]}
    # Every hash is of the original bytes, none of `other`'s tampered ones.
    for name, data in FIXTURE_FILES.items():
        assert by_name[name]["size"] == len(data)
        assert by_name[name]["sha256"] == hashlib.sha256(data).hexdigest()
    assert _verify(out, tmp_path / "dist-original") == rm.EXIT_OK


def test_generate_refuses_an_oversized_artifact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    dist = _write_artifacts(tmp_path / "dist")
    monkeypatch.setattr(rm, "MAX_ARTIFACT_BYTES", 16)
    out = tmp_path / "m.json"
    assert rm.main(_gen_args(dist, out)) == rm.EXIT_REFUSED
    assert "limit" in capsys.readouterr().err
    assert not out.exists()


def test_generate_accepts_an_artifact_exactly_at_the_size_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dist = _write_artifacts(tmp_path / "dist")
    monkeypatch.setattr(rm, "MAX_ARTIFACT_BYTES", max(len(d) for d in FIXTURE_FILES.values()))
    assert rm.main(_gen_args(dist, tmp_path / "m.json")) == rm.EXIT_OK


def test_generate_refuses_too_many_entries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    dist = _write_artifacts(tmp_path / "dist")
    monkeypatch.setattr(rm, "MAX_ARTIFACTS", len(FIXTURE_FILES) - 1)
    out = tmp_path / "m.json"
    assert rm.main(_gen_args(dist, out)) == rm.EXIT_REFUSED
    assert "more than" in capsys.readouterr().err
    assert not out.exists()
    monkeypatch.setattr(rm, "MAX_ARTIFACTS", len(FIXTURE_FILES))
    assert rm.main(_gen_args(dist, out)) == rm.EXIT_OK


def _grow_on_fdopen(monkeypatch: pytest.MonkeyPatch, victim: Path, extra: bytes) -> list[bool]:
    """Append *extra* to *victim* once, after its descriptor was fstat'ed and before it is read."""
    real_fdopen = os.fdopen
    grown: list[bool] = []

    def growing(fd: int, *args: Any, **kwargs: Any) -> Any:
        if not grown and os.path.samestat(os.fstat(fd), os.stat(victim)):
            with victim.open("ab") as handle:
                handle.write(extra)
            grown.append(True)
        return real_fdopen(fd, *args, **kwargs)

    monkeypatch.setattr(rm.os, "fdopen", growing)
    return grown


def test_generate_refuses_a_file_that_changes_while_it_is_hashed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    dist = _write_artifacts(tmp_path / "dist")
    grown = _grow_on_fdopen(monkeypatch, dist / f"novafabric-{VERSION}.tgz", b"more")
    out = tmp_path / "m.json"
    assert rm.main(_gen_args(dist, out)) == rm.EXIT_REFUSED
    assert grown == [True]
    assert "changed while" in capsys.readouterr().err
    assert not out.exists()


def test_generate_refuses_a_same_size_rewrite_with_its_mtime_set_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Size and mtime alone would pass this; the status-change time does not."""
    dist = _write_artifacts(tmp_path / "dist")
    name = f"novafabric-{VERSION}.tgz"
    victim = dist / name
    real_fdopen = os.fdopen
    rewritten: list[bool] = []

    def rewriting(fd: int, *args: Any, **kwargs: Any) -> Any:
        if not rewritten and os.path.samestat(os.fstat(fd), os.stat(victim)):
            original = os.stat(victim)
            replacement = b"X" * original.st_size  # same size, other bytes
            # The kernel's ctime clock is coarse (a few ms on older kernels), so
            # rewrite until the status-change time has visibly moved.
            for _ in range(400):
                victim.write_bytes(replacement)
                os.utime(victim, ns=(original.st_atime_ns, original.st_mtime_ns))
                now = os.stat(victim)
                if now.st_ctime_ns != original.st_ctime_ns:
                    break
                time.sleep(0.005)
            assert now.st_size == original.st_size
            assert now.st_mtime_ns == original.st_mtime_ns
            assert now.st_ctime_ns != original.st_ctime_ns
            rewritten.append(True)
        return real_fdopen(fd, *args, **kwargs)

    monkeypatch.setattr(rm.os, "fdopen", rewriting)
    out = tmp_path / "m.json"
    assert rm.main(_gen_args(dist, out)) == rm.EXIT_REFUSED
    assert rewritten == [True]
    assert "changed while" in capsys.readouterr().err
    assert not out.exists()


def test_hash_fd_stops_reading_past_the_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    victim = tmp_path / "f.bin"
    victim.write_bytes(b"abc")
    grown = _grow_on_fdopen(monkeypatch, victim, b"d" * 10)
    fd = os.open(victim, os.O_RDONLY)
    # 3 bytes at fstat, so the up-front check passes; the read sees 13 and stops.
    with pytest.raises(rm.ArtifactTooLarge):
        rm.hash_fd(fd, "f.bin", max_bytes=5)
    assert grown == [True]


def test_hash_fd_limits_are_opt_in(tmp_path: Path) -> None:
    """verify keeps its behaviour: no limit and no stability check unless asked."""
    victim = tmp_path / "f.bin"
    victim.write_bytes(b"abcdef")
    with pytest.raises(rm.ArtifactTooLarge):
        rm.hash_fd(os.open(victim, os.O_RDONLY), "f.bin", max_bytes=5)
    assert rm.hash_fd(os.open(victim, os.O_RDONLY), "f.bin") == (
        6,
        hashlib.sha256(b"abcdef").hexdigest(),
    )


def test_downloaded_subset_of_public_assets_reports_exactly_what_was_not_downloaded(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The docs recipe: the wheel and chart fetched from public channels, nothing else.

    The downloaded files verify; every listed file not fetched is MISSING (exit 4),
    by name, so a reader can tell "not downloaded" from "differs" (exit 1).
    """
    _, out = _generate(tmp_path)
    downloaded = tmp_path / "downloaded"
    downloaded.mkdir()
    fetched = [f"novafabric-{VERSION}-py3-none-any.whl", f"novafabric-{VERSION}.tgz"]
    for name in fetched:
        (downloaded / name).write_bytes(FIXTURE_FILES[name])
    report = _verify_json(out, downloaded, capsys)
    assert report["exit_code"] == rm.EXIT_MISSING
    assert sorted(report["verified"]) == sorted(fetched)
    assert sorted(report["missing"]) == sorted(set(FIXTURE_FILES) - set(fetched))
    assert report["mismatched"] == [] and report["extra"] == []


def test_missing_artifact(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _, out = _generate(tmp_path)
    (tmp_path / "dist" / "novafabric-sbom.cyclonedx.json").unlink()
    assert _verify(out, tmp_path / "dist") == rm.EXIT_MISSING
    report = _verify_json(out, tmp_path / "dist", capsys)
    assert report["missing"] == ["novafabric-sbom.cyclonedx.json"]


def test_extra_artifact(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _, out = _generate(tmp_path)
    (tmp_path / "dist" / "unlisted-installer.sh").write_bytes(b"#!/bin/sh\n")
    assert _verify(out, tmp_path / "dist") == rm.EXIT_EXTRA
    report = _verify_json(out, tmp_path / "dist", capsys)
    assert report["extra"] == ["unlisted-installer.sh"]
    assert sorted(report["verified"]) == sorted(FIXTURE_FILES)


def test_every_problem_is_reported_and_the_exit_code_follows_precedence(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _, out = _generate(tmp_path)
    dist = tmp_path / "dist"
    (dist / f"novafabric-{VERSION}.tgz").write_bytes(b"other")
    (dist / "novafabric-sbom.cyclonedx.json").unlink()
    (dist / "stowaway.bin").write_bytes(b"x")
    report = _verify_json(out, dist, capsys)
    assert report["exit_code"] == rm.EXIT_MISMATCH
    assert len(report["mismatched"]) == 1
    assert report["missing"] == ["novafabric-sbom.cyclonedx.json"]
    assert report["extra"] == ["stowaway.bin"]

    (dist / f"novafabric-{VERSION}.tgz").write_bytes(FIXTURE_FILES[f"novafabric-{VERSION}.tgz"])
    assert _verify(out, dist) == rm.EXIT_MISSING


def test_exit_codes_are_distinct() -> None:
    codes = [
        rm.EXIT_OK,
        rm.EXIT_MISMATCH,
        rm.EXIT_USAGE,
        rm.EXIT_MALFORMED,
        rm.EXIT_MISSING,
        rm.EXIT_EXTRA,
    ]
    assert len(set(codes)) == len(codes)


# --------------------------------------------------------------------------- malformed


def _mutations() -> dict[str, bytes]:
    base = _base_manifest()

    def canon(update: dict[str, Any]) -> bytes:
        data = json.loads(json.dumps(base))
        data.update(update)
        return bytes(rm.canonical_bytes(data))

    art = base["artifacts"][0]
    return {
        "not json": b"{not json\n",
        "empty": b"",
        "array": b"[]\n",
        "not ascii": rm.canonical_bytes(base).replace(b"a.whl", "ä.whl".encode()),
        "pretty printed": (json.dumps(base, indent=2, sort_keys=True) + "\n").encode(),
        "no trailing newline": rm.canonical_bytes(base).rstrip(b"\n"),
        "duplicate key": b'{"kind":"a","kind":"b"}\n',
        "nan": rm.canonical_bytes(base).replace(b'"size":3', b'"size":NaN'),
        "wrong kind": canon({"kind": "something-else"}),
        "future format": canon({"format_version": max(rm.SUPPORTED_FORMAT_VERSIONS) + 1}),
        "bool format": canon({"format_version": True}),
        "unknown key": canon({"signature": "x"}),
        "bad version": canon({"version": "latest"}),
        "short sha": canon({"source": {"git_sha": "abc123"}}),
        "tag mismatch": canon({"source": {"git_sha": SHA, "tag": "v9.9.9"}}),
        "no artifacts": canon({"artifacts": []}),
        "bool size": canon({"artifacts": [{**art, "size": True}]}),
        "negative size": canon({"artifacts": [{**art, "size": -1}]}),
        "upper hex": canon({"artifacts": [{**art, "sha256": art["sha256"].upper()}]}),
        "unknown artifact kind": canon({"artifacts": [{**art, "kind": "exe"}]}),
        "duplicate artifact": canon({"artifacts": [art, {**art, "name": "A.WHL"}]}),
        "image by tag": canon(
            {"images": [{"repository": "ghcr.io/mskazemi/novafabric", "digest": "latest"}]}
        ),
        "image wrong type": canon({"images": [{"repository": 1, "digest": 2}]}),
        "too large": b" " * (rm.MAX_MANIFEST_BYTES + 1),
    }


@pytest.mark.parametrize("case", sorted(_mutations()))
def test_malformed_manifest_is_refused(tmp_path: Path, case: str) -> None:
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "a.whl").write_bytes(b"abc")
    manifest = tmp_path / "m.json"
    manifest.write_bytes(_mutations()[case])
    with pytest.raises(rm.ManifestError):
        rm.parse_manifest(manifest.read_bytes())
    assert _verify(manifest, dist) == rm.EXIT_MALFORMED


def test_the_base_manifest_used_for_mutations_is_itself_valid(tmp_path: Path) -> None:
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "a.whl").write_bytes(b"abc")
    manifest = _write_manifest(tmp_path / "m.json", _base_manifest())
    assert _verify(manifest, dist) == rm.EXIT_OK


def test_unreadable_manifest_is_malformed(tmp_path: Path) -> None:
    (tmp_path / "dist").mkdir()
    assert _verify(tmp_path / "absent.json", tmp_path / "dist") == rm.EXIT_MALFORMED


# --------------------------------------------------------------------------- path traversal


@pytest.mark.parametrize(
    "name",
    [
        "../secret.txt",
        "../../etc/passwd",
        "/etc/passwd",
        "sub/a.whl",
        "..",
        ".",
        ".hidden",
        "a\\..\\secret.txt",
        "-rf",
        "",
        "a\x00b",
        "a\nb",
        "x" * 256,
    ],
)
def test_path_traversal_in_artifact_names_is_refused(tmp_path: Path, name: str) -> None:
    # A real file outside the artifact directory that the traversal would reach.
    secret = tmp_path / "secret.txt"
    secret.write_bytes(b"abc")
    dist = tmp_path / "dist"
    dist.mkdir()
    manifest = _base_manifest()
    manifest["artifacts"][0]["name"] = name
    path = _write_manifest(tmp_path / "m.json", manifest)
    assert _verify(path, dist) == rm.EXIT_MALFORMED


# --------------------------------------------------------------------------- generate refusals


def _gen_args(dist: Path, out: Path, *extra: str) -> list[str]:
    return [
        "generate",
        "--dir",
        str(dist),
        "--version",
        VERSION,
        "--git-sha",
        SHA,
        "--out",
        str(out),
        *extra,
    ]


def test_generate_refuses_a_symlink_in_the_artifact_dir(tmp_path: Path) -> None:
    dist = _write_artifacts(tmp_path / "dist")
    target = tmp_path / "outside.bin"
    target.write_bytes(b"x")
    os.symlink(target, dist / "linked.bin")
    out = tmp_path / "m.json"
    assert rm.main(_gen_args(dist, out)) == rm.EXIT_REFUSED
    assert not out.exists()


def test_generate_refuses_a_subdirectory(tmp_path: Path) -> None:
    dist = _write_artifacts(tmp_path / "dist")
    (dist / "nested").mkdir()
    assert rm.main(_gen_args(dist, tmp_path / "m.json")) == rm.EXIT_REFUSED


def test_generate_refuses_an_unsafe_file_name(tmp_path: Path) -> None:
    dist = _write_artifacts(tmp_path / "dist")
    (dist / ".env").write_bytes(b"SECRET=1")
    assert rm.main(_gen_args(dist, tmp_path / "m.json")) == rm.EXIT_REFUSED


def test_generate_refuses_an_empty_directory(tmp_path: Path) -> None:
    (tmp_path / "dist").mkdir()
    assert rm.main(_gen_args(tmp_path / "dist", tmp_path / "m.json")) == rm.EXIT_REFUSED


@pytest.mark.parametrize(
    "extra",
    [
        ["--tag", "v0.109.0"],
        ["--image", "ghcr.io/mskazemi/novafabric:0.110.0"],
        ["--image", "GHCR.IO/MSKazemi/novafabric@sha256:" + "ab" * 32],
        ["--image", IMAGE, "--image", IMAGE],
    ],
)
def test_generate_refuses_inconsistent_or_mutable_inputs(tmp_path: Path, extra: list[str]) -> None:
    dist = _write_artifacts(tmp_path / "dist")
    assert rm.main(_gen_args(dist, tmp_path / "m.json", *extra)) == rm.EXIT_REFUSED


@pytest.mark.parametrize(
    ("flag", "value"), [("--version", "v0.110.0"), ("--git-sha", "HEAD"), ("--git-sha", SHA[:12])]
)
def test_generate_refuses_bad_version_or_sha(tmp_path: Path, flag: str, value: str) -> None:
    dist = _write_artifacts(tmp_path / "dist")
    args = _gen_args(dist, tmp_path / "m.json")
    args[args.index(flag) + 1] = value
    assert rm.main(args) == rm.EXIT_REFUSED


def test_generate_refuses_an_output_inside_the_artifact_dir(tmp_path: Path) -> None:
    dist = _write_artifacts(tmp_path / "dist")
    out = dist / "release-manifest.json"
    assert rm.main(_gen_args(dist, out)) == rm.EXIT_USAGE
    assert not out.exists()


def test_verify_refuses_a_missing_directory(tmp_path: Path) -> None:
    _, out = _generate(tmp_path)
    assert _verify(out, tmp_path / "nope") == rm.EXIT_USAGE


def test_script_is_standard_library_only() -> None:
    """It must run on a clean host before anything is installed."""
    source = (REPO / "scripts" / "release_manifest.py").read_text(encoding="utf-8")
    stdlib = set(sys.stdlib_module_names) | {"__future__"}
    for line in source.splitlines():
        stripped = line.strip()
        if stripped.startswith(("import ", "from ")) and not line.startswith(" "):
            module = stripped.split()[1].split(".")[0]
            assert module in stdlib, f"non-stdlib import {module!r} in release_manifest.py"


# --------------------------------------------------------------------------- format version 2: charts

CHART_REPO = "ghcr.io/mskazemi/charts/novafabric"
CHART_DIGEST = "sha256:" + "cd" * 32
PUBLISHED_V1 = (
    Path(__file__).parent / "fixtures" / "release_manifest" / "v0.110.0-release-manifest.json"
)


def _v2_manifest() -> dict[str, Any]:
    return {
        **_base_manifest(),
        "format_version": 2,
        "charts": [{"repository": CHART_REPO, "version": VERSION, "digest": CHART_DIGEST}],
    }


def test_the_published_v0_110_0_manifest_still_parses_byte_for_byte() -> None:
    # Signed and attached to the v0.110.0 GitHub Release: a newer reader must accept it.
    raw = PUBLISHED_V1.read_bytes()
    data = rm.parse_manifest(raw)
    assert data["format_version"] == 1
    assert "charts" not in data
    assert rm.canonical_bytes(data) == raw


def test_without_a_chart_generate_still_writes_format_version_1(tmp_path: Path) -> None:
    code, out = _generate(tmp_path)
    assert code == 0
    data = json.loads(out.read_bytes())
    assert data["format_version"] == 1
    assert set(data) == {"kind", "format_version", "version", "source", "artifacts", "images"}


@pytest.mark.parametrize("prefix", ["", "oci://"])
def test_a_chart_digest_writes_format_version_2(
    tmp_path: Path, prefix: str, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out = _generate(tmp_path, "--chart", f"{prefix}{CHART_REPO}@{CHART_DIGEST}")
    assert code == 0
    data = json.loads(out.read_bytes())
    assert data["format_version"] == 2
    assert data["charts"] == [
        {"repository": CHART_REPO, "version": VERSION, "digest": CHART_DIGEST}
    ]
    report = _verify_json(out, tmp_path / "dist", capsys)
    assert report["exit_code"] == 0
    assert report["charts_not_checked_offline"] == [f"oci://{CHART_REPO}:{VERSION}@{CHART_DIGEST}"]


def test_the_text_report_lists_the_chart_as_not_checked_offline(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _, out = _generate(tmp_path, "--chart", f"{CHART_REPO}@{CHART_DIGEST}")
    capsys.readouterr()
    assert _verify(out, tmp_path / "dist") == 0
    assert f"not checked offline: chart oci://{CHART_REPO}:{VERSION}@{CHART_DIGEST}" in (
        capsys.readouterr().out
    )


@pytest.mark.parametrize(
    "chart",
    [
        f"{CHART_REPO}:0.110.0",  # a tag, not a digest
        f"{CHART_REPO}@sha256:" + "cd" * 31,  # short digest
        f"{CHART_REPO.upper()}@{CHART_DIGEST}",  # OCI references are lowercase
        f"https://{CHART_REPO}@{CHART_DIGEST}",
    ],
)
def test_a_malformed_chart_reference_is_refused(tmp_path: Path, chart: str) -> None:
    code, out = _generate(tmp_path, "--chart", chart)
    assert code == rm.EXIT_REFUSED
    assert not out.exists()


def test_the_same_chart_repository_twice_is_refused(tmp_path: Path) -> None:
    other = "sha256:" + "ef" * 32
    code, _ = _generate(
        tmp_path, "--chart", f"{CHART_REPO}@{CHART_DIGEST}", "--chart", f"{CHART_REPO}@{other}"
    )
    assert code == rm.EXIT_REFUSED


def test_the_v2_base_manifest_is_valid() -> None:
    assert rm.parse_manifest(rm.canonical_bytes(_v2_manifest()))["format_version"] == 2


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda m: m.pop("charts"), "lacks"),
        (lambda m: m.update(charts=[]), "non-empty"),
        (lambda m: m["charts"][0].update(version="0.109.0"), "is not the release version"),
        (lambda m: m["charts"][0].update(digest="sha256:" + "z" * 64), "charts[0]"),
        (lambda m: m["charts"][0].update(extra="x"), "charts[0]"),
        (lambda m: m["charts"].append(dict(m["charts"][0])), "listed twice"),
        (lambda m: m.update(format_version=1), "charts"),  # a v1 manifest cannot carry charts
        (lambda m: m.update(format_version=3), "not supported"),
        (lambda m: m.update(format_version=True), "not supported"),
    ],
)
def test_a_defective_v2_manifest_is_malformed(mutate: Any, message: str) -> None:
    manifest = _v2_manifest()
    mutate(manifest)
    with pytest.raises(rm.ManifestError, match=re.escape(message)):
        rm.parse_manifest(rm.canonical_bytes(manifest))


# --------------------------------------------------------------------------- format stability
#
# docs/release-manifest.md states that the format is stable. These tests are that statement.

#: One manifest per format version ever written, as the bytes a release really carried.
#: Never regenerate or edit them. A new format version adds a row; no row is ever removed.
PUBLISHED_BY_VERSION = {
    1: PUBLISHED_V1,
    2: PUBLISHED_V1.with_name("v0.112.0-release-manifest.json"),
}


def test_the_reader_supports_every_format_version_from_the_first() -> None:
    every = tuple(range(1, max(rm.SUPPORTED_FORMAT_VERSIONS) + 1))
    assert rm.SUPPORTED_FORMAT_VERSIONS == every
    assert tuple(sorted(PUBLISHED_BY_VERSION)) == every


@pytest.mark.parametrize("fmt", sorted(PUBLISHED_BY_VERSION))
def test_verify_reads_a_published_manifest_of_every_format_version(
    tmp_path: Path, fmt: int, capsys: pytest.CaptureFixture[str]
) -> None:
    manifest = PUBLISHED_BY_VERSION[fmt]
    data = rm.parse_manifest(manifest.read_bytes())
    assert data["format_version"] == fmt
    # The release files are not here, so a manifest that was read lists them as missing;
    # one that was not read is exit 3.
    empty = tmp_path / "empty"
    empty.mkdir()
    report = _verify_json(manifest, empty, capsys)
    assert report["exit_code"] == rm.EXIT_MISSING
    assert sorted(report["missing"]) == sorted(a["name"] for a in data["artifacts"])


@pytest.mark.parametrize("fmt", sorted(PUBLISHED_BY_VERSION))
def test_a_newer_format_version_is_refused_with_exit_3(
    tmp_path: Path, fmt: int, capsys: pytest.CaptureFixture[str]
) -> None:
    # Only the number changes: the refusal must not depend on a new field being there.
    newer = max(rm.SUPPORTED_FORMAT_VERSIONS) + 1
    data = json.loads(PUBLISHED_BY_VERSION[fmt].read_bytes())
    data["format_version"] = newer
    manifest = _write_manifest(tmp_path / "m.json", data)
    capsys.readouterr()
    assert _verify(manifest, tmp_path) == rm.EXIT_MALFORMED
    captured = capsys.readouterr()
    assert f"format_version {newer} is not supported" in captured.out + captured.err


@pytest.mark.parametrize("fmt", sorted(PUBLISHED_BY_VERSION))
def test_a_field_added_without_a_new_format_version_is_refused(tmp_path: Path, fmt: int) -> None:
    data = json.loads(PUBLISHED_BY_VERSION[fmt].read_bytes())
    data["added_later"] = "x"
    manifest = _write_manifest(tmp_path / "m.json", data)
    assert _verify(manifest, tmp_path) == rm.EXIT_MALFORMED
