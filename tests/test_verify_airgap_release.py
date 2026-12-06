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

"""Offline checks of a complete air-gap release directory (issue #234, first slice).

The image archives here are synthetic OCI image layouts with real content
addresses, shaped like ``docker save`` output on the containerd image store:
``oci-layout``, ``index.json``, ``manifest.json`` and ``blobs/sha256/<hex>``,
with a multi-platform index of which only some platforms are present.
"""

from __future__ import annotations

import gzip
import hashlib
import importlib.util
import io
import json
import os
import sys
import tarfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "verify_airgap_release.py"

_spec = importlib.util.spec_from_file_location("verify_airgap_release_script", SCRIPT)
assert _spec and _spec.loader
va = importlib.util.module_from_spec(_spec)
sys.modules["verify_airgap_release_script"] = va
_spec.loader.exec_module(va)
rm = va.release_manifest()
cb = va.compose_bundle()

VERSION = "0.110.0"
SHA = "0123456789abcdef0123456789abcdef01234567"
NOVA = "ghcr.io/mskazemi/novafabric"
OCI_INDEX = "application/vnd.oci.image.index.v1+json"
OCI_MANIFEST = "application/vnd.oci.image.manifest.v1+json"


# ── synthetic OCI image archives ──────────────────────────────────────────────


def _digest(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _json(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True).encode()


@dataclass
class Image:
    """One multi-platform image: its index digest and the blobs of each platform."""

    digest: str
    index: bytes
    blobs: dict[str, bytes] = field(default_factory=dict)  # hex -> bytes
    platform_blobs: dict[str, list[str]] = field(default_factory=dict)  # platform -> hexes
    manifest_json: list[dict[str, Any]] = field(default_factory=list)


def make_image(seed: str, platforms: tuple[str, ...] = ("linux/amd64", "linux/arm64")) -> Image:
    blobs: dict[str, bytes] = {}
    platform_blobs: dict[str, list[str]] = {}
    descriptors = []
    manifest_json = []
    for platform in platforms:
        os_name, arch = platform.split("/")
        config = _json({"architecture": arch, "os": os_name, "seed": seed})
        layer = f"layer of {seed} for {platform}".encode() * 50
        manifest = _json(
            {
                "schemaVersion": 2,
                "mediaType": OCI_MANIFEST,
                "config": {
                    "mediaType": "application/vnd.oci.image.config.v1+json",
                    "digest": _digest(config),
                    "size": len(config),
                },
                "layers": [
                    {
                        "mediaType": "application/vnd.oci.image.layer.v1.tar+gzip",
                        "digest": _digest(layer),
                        "size": len(layer),
                    }
                ],
            }
        )
        hexes = []
        for data in (manifest, config, layer):
            blobs[_digest(data)[7:]] = data
            hexes.append(_digest(data)[7:])
        platform_blobs[platform] = hexes
        descriptors.append(
            {
                "mediaType": OCI_MANIFEST,
                "digest": _digest(manifest),
                "size": len(manifest),
                "platform": {"os": os_name, "architecture": arch},
            }
        )
        manifest_json.append(
            {
                "Config": f"blobs/sha256/{_digest(config)[7:]}",
                "RepoTags": [f"{seed}:latest"],
                "Layers": [f"blobs/sha256/{_digest(layer)[7:]}"],
            }
        )
    index = _json({"schemaVersion": 2, "mediaType": OCI_INDEX, "manifests": descriptors})
    blobs[_digest(index)[7:]] = index
    return Image(
        digest=_digest(index),
        index=index,
        blobs=blobs,
        platform_blobs=platform_blobs,
        manifest_json=manifest_json,
    )


def archive_members(
    *images: Image, keep: tuple[str, ...] = ("linux/amd64",)
) -> dict[str, bytes | None]:
    """Members of an OCI-layout tar holding *images*; only the *keep* platforms' blobs.

    A value of None is a directory entry.
    """
    members: dict[str, bytes | None] = {"blobs": None, "blobs/sha256": None}
    roots = []
    legacy = []
    for image in images:
        hexes = {image.digest[7:]}
        for platform in keep:
            hexes.update(image.platform_blobs[platform])
        for hex_digest in sorted(hexes):
            members[f"blobs/sha256/{hex_digest}"] = image.blobs[hex_digest]
        roots.append({"mediaType": OCI_INDEX, "digest": image.digest, "size": len(image.index)})
        legacy += [image.manifest_json[list(image.platform_blobs).index(p)] for p in keep]
    members["index.json"] = _json({"schemaVersion": 2, "manifests": roots})
    members["manifest.json"] = _json(legacy)
    members["oci-layout"] = _json({"imageLayoutVersion": "1.0.0"})
    return members


def write_tar(
    path: Path,
    members: dict[str, bytes | None],
    links: dict[str, str] | None = None,
    pax: dict[str, dict[str, str]] | None = None,
    global_pax: dict[str, str] | None = None,
) -> Path:
    """Write *members* (None = directory); *pax* adds extended-header records per member."""
    with tarfile.open(path, "w", format=tarfile.PAX_FORMAT, pax_headers=global_pax or {}) as tar:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.pax_headers = dict((pax or {}).get(name, {}))
            if data is None:
                info.type = tarfile.DIRTYPE
                tar.addfile(info)
            else:
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
        for name, target in (links or {}).items():
            info = tarfile.TarInfo(name)
            info.type = tarfile.SYMTYPE
            info.linkname = target
            tar.addfile(info)
    return path


def raw_header(name: str, typeflag: bytes, size: int = 0) -> bytes:
    """One ustar header block with any type flag and a correct checksum."""
    info = tarfile.TarInfo(name)
    info.size = size
    block = bytearray(info.tobuf(format=tarfile.USTAR_FORMAT))
    block[156:157] = typeflag
    block[148:156] = b" " * 8
    block[148:156] = b"%06o\0 " % sum(block)
    return bytes(block)


# ── a complete release directory ──────────────────────────────────────────────


@dataclass
class Release:
    root: Path
    directory: Path
    manifest: Path
    nova: Image
    postgres: Image

    def regenerate(self, *images: str) -> None:
        """Rewrite the release manifest for the directory as it is now."""
        refs = list(images) if images else [f"{NOVA}@{self.nova.digest}"]
        manifest = rm.build_manifest(
            self.directory, version=VERSION, git_sha=SHA, tag=f"v{VERSION}", images=refs
        )
        self.manifest.write_bytes(rm.canonical_bytes(manifest))


def make_release(tmp_path: Path) -> Release:
    directory = tmp_path / "airgap"
    directory.mkdir()
    nova = make_image("nova")
    postgres = make_image("postgres", platforms=("linux/amd64",))
    (directory / f"novafabric-{VERSION}-py3-none-any.whl").write_bytes(b"fake wheel")
    (directory / f"novafabric-{VERSION}.tar.gz").write_bytes(b"fake sdist")
    (directory / "novafabric-sbom.cyclonedx.json").write_bytes(b'{"bomFormat":"CycloneDX"}')
    bundle = cb.build(
        VERSION,
        {NOVA: nova.digest, "postgres": postgres.digest},
        mtime=0,
    )
    (directory / bundle.file_name).write_bytes(bundle.data)
    write_tar(directory / "novafabric.oci.tar", archive_members(nova))
    write_tar(directory / "postgres.oci.tar", archive_members(postgres))
    release = Release(tmp_path, directory, tmp_path / "release-manifest.json", nova, postgres)
    release.regenerate()
    return release


def run(release: Release, capsys: pytest.CaptureFixture[str]) -> dict[str, Any]:
    capsys.readouterr()
    code = va.main(["--manifest", str(release.manifest), "--dir", str(release.directory), "--json"])
    report: dict[str, Any] = json.loads(capsys.readouterr().out)
    assert report["exit_code"] == code
    return report


# ── success ──────────────────────────────────────────────────────────────────


def test_a_complete_directory_verifies_offline(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    release = make_release(tmp_path)
    report = run(release, capsys)
    assert report["exit_code"] == rm.EXIT_OK, report
    assert report["mismatched"] == report["missing"] == report["extra"] == []
    assert report["compose_bundle"] == f"novafabric-compose-{VERSION}.tar.gz"
    checked = {i["archive"]: i for i in report["images_checked_offline"]}
    assert checked["novafabric.oci.tar"]["reference"].endswith(f"@{release.nova.digest}")
    # Only the platform that was saved counts; arm64 is listed in the index but absent.
    assert checked["novafabric.oci.tar"]["platforms"] == ["linux/amd64"]
    assert checked["postgres.oci.tar"]["platforms"] == ["linux/amd64"]
    # The release manifest's image was matched to an archive, so it is checked now.
    assert report["images_not_checked_offline"] == []
    assert report["manifest_signature"] == va.SIGNATURE_NOT_CHECKED


def test_text_output_and_the_signature_warning(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    release = make_release(tmp_path)
    capsys.readouterr()
    code = va.main(["--manifest", str(release.manifest), "--dir", str(release.directory)])
    captured = capsys.readouterr()
    assert code == rm.EXIT_OK
    assert "2 image(s) offline" in captured.out
    assert "unsigned" in captured.err


def test_the_manifest_may_sit_in_the_directory(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    release = make_release(tmp_path)
    inside = release.directory / "release-manifest.json"
    inside.write_bytes(release.manifest.read_bytes())
    release.manifest = inside
    assert run(release, capsys)["exit_code"] == rm.EXIT_OK


def test_all_platforms_present_are_all_reported(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    release = make_release(tmp_path)
    write_tar(
        release.directory / "novafabric.oci.tar",
        archive_members(release.nova, keep=("linux/amd64", "linux/arm64")),
    )
    release.regenerate()
    report = run(release, capsys)
    assert report["exit_code"] == rm.EXIT_OK, report
    nova = next(i for i in report["images_checked_offline"] if i["archive"] == "novafabric.oci.tar")
    assert nova["platforms"] == ["linux/amd64", "linux/arm64"]


# ── image archive failures ───────────────────────────────────────────────────


def _rewrite_archive(
    release: Release, name: str, members: dict[str, bytes | None], **kw: Any
) -> None:
    write_tar(release.directory / name, members, **kw)
    release.regenerate()  # the manifest matches: only the image check can catch it


def test_a_blob_that_does_not_match_its_digest_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    release = make_release(tmp_path)
    members = archive_members(release.nova)
    layer_hex = release.nova.platform_blobs["linux/amd64"][2]
    members[f"blobs/sha256/{layer_hex}"] = b"a different layer"
    _rewrite_archive(release, "novafabric.oci.tar", members)
    report = run(release, capsys)
    assert report["exit_code"] == rm.EXIT_MISMATCH
    assert any("does not match its digest" in m for m in report["mismatched"])
    assert any(m.startswith("image archive for ghcr.io") for m in report["missing"])


def test_an_archive_of_an_image_that_is_not_pinned_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    release = make_release(tmp_path)
    other = make_image("not-postgres", platforms=("linux/amd64",))
    _rewrite_archive(release, "postgres.oci.tar", archive_members(other))
    report = run(release, capsys)
    assert report["extra"] == [
        f"postgres.oci.tar: holds image {other.digest}, which the Compose bundle does not pin"
    ]
    assert len(report["missing"]) == 1
    assert release.postgres.digest in report["missing"][0]
    assert report["exit_code"] == rm.EXIT_MISSING


def test_a_pinned_image_without_an_archive_is_missing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    release = make_release(tmp_path)
    (release.directory / "postgres.oci.tar").unlink()
    release.regenerate()
    report = run(release, capsys)
    assert report["exit_code"] == rm.EXIT_MISSING
    assert len(report["missing"]) == 1
    assert report["missing"][0].startswith("image archive for postgres:")


def test_an_index_with_no_complete_platform_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    release = make_release(tmp_path)
    members = archive_members(release.nova)
    del members[f"blobs/sha256/{release.nova.platform_blobs['linux/amd64'][2]}"]
    members["manifest.json"] = _json([])
    _rewrite_archive(release, "novafabric.oci.tar", members)
    report = run(release, capsys)
    assert report["exit_code"] == rm.EXIT_MISMATCH
    assert any("which is missing" in m for m in report["mismatched"])


def test_a_descriptor_size_that_disagrees_with_the_blob_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    release = make_release(tmp_path)
    members = archive_members(release.nova)
    index = json.loads(members["index.json"] or b"")
    index["manifests"][0]["size"] += 1
    members["index.json"] = _json(index)
    _rewrite_archive(release, "novafabric.oci.tar", members)
    report = run(release, capsys)
    assert report["exit_code"] == rm.EXIT_MISMATCH
    assert any("its descriptor says" in m for m in report["mismatched"])


def test_a_stray_blob_fails(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    release = make_release(tmp_path)
    members = archive_members(release.nova)
    stray = b"not part of any image"
    members[f"blobs/sha256/{_digest(stray)[7:]}"] = stray
    _rewrite_archive(release, "novafabric.oci.tar", members)
    report = run(release, capsys)
    assert report["exit_code"] == rm.EXIT_MISMATCH
    assert any("belong to no pinned image" in m for m in report["mismatched"])


def test_docker_manifest_json_may_name_only_pinned_blobs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    release = make_release(tmp_path)
    members = archive_members(release.nova)
    members["manifest.json"] = _json(
        [{"Config": "blobs/sha256/" + "0" * 64, "RepoTags": ["x:y"], "Layers": ["../evil.tar"]}]
    )
    _rewrite_archive(release, "novafabric.oci.tar", members)
    report = run(release, capsys)
    assert report["exit_code"] == rm.EXIT_MISMATCH
    assert sum("not a blob of a pinned image" in m for m in report["mismatched"]) == 2


@pytest.mark.parametrize("extra", ["evil.sh", "blobs/sha256/../../x", "repositories"])
def test_an_unexpected_entry_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], extra: str
) -> None:
    release = make_release(tmp_path)
    members = archive_members(release.nova)
    members[extra] = b"#!/bin/sh\n"
    _rewrite_archive(release, "novafabric.oci.tar", members)
    report = run(release, capsys)
    assert report["exit_code"] == rm.EXIT_MISMATCH
    assert any("unexpected entry" in m for m in report["mismatched"])


def test_a_link_entry_fails(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    release = make_release(tmp_path)
    _rewrite_archive(
        release,
        "novafabric.oci.tar",
        archive_members(release.nova),
        links={"blobs/sha256/" + "1" * 64: "/etc/passwd"},
    )
    report = run(release, capsys)
    assert report["exit_code"] == rm.EXIT_MISMATCH
    assert any("not a regular file" in m for m in report["mismatched"])


def test_a_compressed_archive_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    release = make_release(tmp_path)
    path = release.directory / "novafabric.oci.tar"
    path.write_bytes(gzip.compress(path.read_bytes(), mtime=0))
    release.regenerate()
    report = run(release, capsys)
    assert report["exit_code"] == rm.EXIT_MISMATCH
    assert any("not a readable uncompressed tar" in m for m in report["mismatched"])


def test_an_archive_without_an_oci_layout_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    release = make_release(tmp_path)
    members = archive_members(release.nova)
    del members["oci-layout"]
    _rewrite_archive(release, "novafabric.oci.tar", members)
    report = run(release, capsys)
    assert any("oci-layout is missing" in m for m in report["mismatched"])


def test_json_documents_are_read_with_a_bound(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    release = make_release(tmp_path)
    monkeypatch.setattr(va, "MAX_JSON_BYTES", 16)
    report = run(release, capsys)
    assert report["exit_code"] == rm.EXIT_MISMATCH
    assert any("larger than 16 bytes" in m for m in report["mismatched"])


def test_the_number_of_archive_entries_is_bounded(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    release = make_release(tmp_path)
    monkeypatch.setattr(va, "MAX_IMAGE_MEMBERS", 3)
    report = run(release, capsys)
    assert report["exit_code"] == rm.EXIT_MISMATCH
    assert any("more than 3 entries" in m for m in report["mismatched"])


def test_a_tampered_archive_is_reported_once_and_not_parsed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    release = make_release(tmp_path)
    with (release.directory / "postgres.oci.tar").open("ab") as handle:
        handle.write(b"\0" * 512)  # changed after the manifest was made
    parsed: list[str] = []
    real = va.inspect_image_archive

    def spy(handle: Any, name: str, pinned: set[str]) -> Any:
        parsed.append(name)
        return real(handle, name, pinned)

    monkeypatch.setattr(va, "inspect_image_archive", spy)
    report = run(release, capsys)
    assert report["exit_code"] == rm.EXIT_MISMATCH
    assert parsed == ["novafabric.oci.tar"]
    assert any(m.startswith("postgres.oci.tar: expected size") for m in report["mismatched"])


def test_an_oversized_extended_header_is_refused_unread(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    release = make_release(tmp_path)
    members = archive_members(release.nova)
    big = {"comment": "x" * (va.MAX_EXTENDED_HEADER_BYTES + 1)}
    _rewrite_archive(release, "novafabric.oci.tar", members, pax={"oci-layout": big})
    report = run(release, capsys)
    assert report["exit_code"] == rm.EXIT_MISMATCH
    assert any("extended header of" in m and "limit" in m for m in report["mismatched"])


def test_a_pax_sparse_entry_is_refused(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    release = make_release(tmp_path)
    members = archive_members(release.nova)
    sparse = {
        "GNU.sparse.major": "1",
        "GNU.sparse.minor": "0",
        "GNU.sparse.name": "blobs/sha256/" + "2" * 64,
        "GNU.sparse.realsize": str(1 << 40),
    }
    members["blobs/sha256/" + "2" * 64] = b"x"
    _rewrite_archive(
        release, "novafabric.oci.tar", members, pax={"blobs/sha256/" + "2" * 64: sparse}
    )
    report = run(release, capsys)
    assert report["exit_code"] == rm.EXIT_MISMATCH
    assert any("sparse entries are refused" in m for m in report["mismatched"])


@pytest.mark.parametrize(("typeflag", "phrase"), [(b"S", "sparse"), (b"g", "global pax header")])
def test_a_gnu_sparse_or_global_header_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], typeflag: bytes, phrase: str
) -> None:
    release = make_release(tmp_path)
    path = release.directory / "novafabric.oci.tar"
    write_tar(path, archive_members(release.nova))
    data = path.read_bytes()
    # Put the crafted header first; the rest of the archive follows unchanged.
    path.write_bytes(raw_header("blobs/sha256/" + "3" * 64, typeflag) + data)
    release.regenerate()
    report = run(release, capsys)
    assert report["exit_code"] == rm.EXIT_MISMATCH
    assert any(phrase in m for m in report["mismatched"])


def test_a_global_pax_header_written_by_tarfile_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    release = make_release(tmp_path)
    _rewrite_archive(
        release, "novafabric.oci.tar", archive_members(release.nova), global_pax={"comment": "x"}
    )
    report = run(release, capsys)
    assert any("global pax header" in m for m in report["mismatched"])


def test_the_bytes_inspected_are_the_bytes_hashed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """An archive replaced after the manifest check, even by a valid one, is refused."""
    release = make_release(tmp_path)
    target = release.directory / "postgres.oci.tar"
    # Same pinned image, different bytes: no directory entries.
    members = {k: v for k, v in archive_members(release.postgres).items() if v is not None}
    replacement = write_tar(tmp_path / "replacement.tar", members)
    assert replacement.read_bytes() != target.read_bytes()
    real = rm.verify_artifacts

    def verify_then_replace(manifest: Any, dir_fd: int) -> Any:
        result = real(manifest, dir_fd)
        os.replace(replacement, target)
        return result

    monkeypatch.setattr(rm, "verify_artifacts", verify_then_replace)
    report = run(release, capsys)
    assert report["exit_code"] == rm.EXIT_MISMATCH
    assert any(
        m.startswith("postgres.oci.tar: changed after it was checked") for m in report["mismatched"]
    )
    assert all(i["archive"] != "postgres.oci.tar" for i in report["images_checked_offline"])


def test_a_truncated_archive_is_refused(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    release = make_release(tmp_path)
    path = release.directory / "novafabric.oci.tar"
    path.write_bytes(path.read_bytes()[:700])
    release.regenerate()
    report = run(release, capsys)
    assert any("not a readable uncompressed tar" in m for m in report["mismatched"])


# ── compose bundle and manifest cross-checks ─────────────────────────────────


def test_a_missing_compose_bundle_is_missing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    release = make_release(tmp_path)
    (release.directory / f"novafabric-compose-{VERSION}.tar.gz").unlink()
    release.regenerate()
    report = run(release, capsys)
    assert report["exit_code"] == rm.EXIT_MISSING
    assert any("lists no Compose bundle" in m for m in report["missing"])
    # Without pins, both archives hold images nobody pinned.
    assert len(report["extra"]) == 2


def test_a_compose_bundle_that_fails_its_own_check_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    release = make_release(tmp_path)
    (release.directory / f"novafabric-compose-{VERSION}.tar.gz").write_bytes(b"not a bundle")
    release.regenerate()
    report = run(release, capsys)
    assert report["exit_code"] == rm.EXIT_MISMATCH
    assert any(m.startswith(f"novafabric-compose-{VERSION}.tar.gz:") for m in report["mismatched"])


def test_a_release_manifest_image_that_disagrees_with_the_compose_pin_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    release = make_release(tmp_path)
    release.regenerate(f"{NOVA}@sha256:{'ab' * 32}")
    report = run(release, capsys)
    assert report["exit_code"] == rm.EXIT_MISMATCH
    assert any("is not the digest the Compose bundle pins" in m for m in report["mismatched"])
    assert report["images_not_checked_offline"] == [f"{NOVA}@sha256:{'ab' * 32}"]


def test_a_directory_without_a_novafabric_distribution_is_incomplete(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    release = make_release(tmp_path)
    (release.directory / f"novafabric-{VERSION}-py3-none-any.whl").unlink()
    (release.directory / f"novafabric-{VERSION}.tar.gz").unlink()
    release.regenerate()
    report = run(release, capsys)
    assert report["exit_code"] == rm.EXIT_MISSING
    assert any("no NovaFabric wheel or sdist" in m for m in report["missing"])


def test_a_malformed_manifest_is_exit_3(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    release = make_release(tmp_path)
    release.manifest.write_bytes(b"{}")
    assert run(release, capsys)["exit_code"] == rm.EXIT_MALFORMED


# ── the directory itself ─────────────────────────────────────────────────────


def test_a_symlinked_directory_is_a_usage_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    release = make_release(tmp_path)
    link = tmp_path / "airgap-link"
    os.symlink(release.directory, link)
    capsys.readouterr()
    assert va.main(["--manifest", str(release.manifest), "--dir", str(link)]) == va.EXIT_USAGE
    assert "symlink" in capsys.readouterr().err


def test_the_directory_that_was_opened_is_the_one_checked(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Swapping --dir for another directory mid-check changes nothing that is read."""
    release = make_release(tmp_path)
    decoy = tmp_path / "decoy"
    decoy.mkdir()
    for entry in release.directory.iterdir():
        (decoy / entry.name).write_bytes(b"decoy")
    real = va.inspect_image_archive
    swapped: list[bool] = []

    def swap_first(handle: Any, name: str, pinned: set[str]) -> Any:
        if not swapped:
            release.directory.rename(tmp_path / "airgap-original")
            os.symlink(decoy, release.directory)
            swapped.append(True)
        return real(handle, name, pinned)

    monkeypatch.setattr(va, "inspect_image_archive", swap_first)
    report = run(release, capsys)
    assert swapped == [True]
    assert report["exit_code"] == rm.EXIT_OK, report
    assert len(report["images_checked_offline"]) == 2


def test_check_manifest_signature_never_claims_a_signature() -> None:
    assert va.check_manifest_signature(object()) == va.SIGNATURE_NOT_CHECKED
    assert "not checked" in va.SIGNATURE_NOT_CHECKED


def test_the_script_is_standard_library_only_and_executable() -> None:
    source = SCRIPT.read_text(encoding="utf-8")
    stdlib = set(sys.stdlib_module_names) | {"__future__"}
    for line in source.splitlines():
        stripped = line.strip()
        if stripped.startswith(("import ", "from ")) and not line.startswith(" "):
            module = stripped.split()[1].split(".")[0]
            assert module in stdlib, f"non-stdlib import {module!r}"
    assert source.startswith("#!/usr/bin/env python3\n")


def test_a_v2_manifest_lists_its_chart_as_not_checked_offline(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    release = make_release(tmp_path)
    chart = "ghcr.io/mskazemi/charts/novafabric@sha256:" + "c" * 64
    manifest = rm.build_manifest(
        release.directory,
        version=VERSION,
        git_sha=SHA,
        tag=f"v{VERSION}",
        images=[f"{NOVA}@{release.nova.digest}"],
        charts=[chart],
    )
    release.manifest.write_bytes(rm.canonical_bytes(manifest))
    capsys.readouterr()
    code = va.main(["--manifest", str(release.manifest), "--dir", str(release.directory)])
    out = capsys.readouterr().out
    assert code == rm.EXIT_OK, out
    expected = f"not checked offline: chart oci://ghcr.io/mskazemi/charts/novafabric:{VERSION}@"
    assert expected in out
    assert run(release, capsys)["charts_not_checked_offline"] == [
        f"oci://{chart.replace('@', f':{VERSION}@')}"
    ]
