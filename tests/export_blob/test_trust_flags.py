"""The export manifest and its verification carry each member's trust flags."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from _flagged_capsule import INCOMPLETE, TAMPERED, flagged_capsule
from _sealed_capsule import seal_home
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.evidence.signing import LocalSigner
from novafabric.export_blob.destinations import resolve_destination
from novafabric.export_blob.service import (
    VerifyStatus,
    export_batch,
    select_capsules,
    verify_export_manifest,
)

KEY = "dev.novafabric.trust_flags"


@pytest.fixture(autouse=True)
def _home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seal_home(tmp_path / "home", monkeypatch)


def _export(tmp_path: Path, capsule: Path, signer: LocalSigner) -> tuple[Any, Path]:
    dest = tmp_path / "dest"
    result = export_batch(select_capsules([str(capsule)]), resolve_destination(str(dest)), signer)
    return result.manifest, dest / "export-manifest.json"


@pytest.mark.parametrize(
    ("metadata", "sealed", "seal_check", "incomplete", "tampered"),
    [
        ({}, True, "verified", False, None),
        ({}, False, "absent", False, None),
        (INCOMPLETE, True, "verified", True, None),
        (INCOMPLETE, False, "absent", True, None),
        (TAMPERED, False, "absent", False, TAMPERED["capture_tampered"]),
    ],
)
def test_the_manifest_records_each_members_flags(
    tmp_path: Path,
    signer: LocalSigner,
    metadata: dict[str, str],
    sealed: bool,
    seal_check: str,
    incomplete: bool,
    tampered: str | None,
) -> None:
    capsule = flagged_capsule(tmp_path / "cap", metadata, sealed=sealed)

    manifest, _ = _export(tmp_path, capsule, signer)

    assert manifest.extensions[KEY] == [
        {
            "content_hash": manifest.members[0].content_hash,
            "seal_check": seal_check,
            "capture_incomplete": incomplete,
            "capture_tampered": tampered,
        }
    ]


@pytest.mark.parametrize(
    ("metadata", "sealed", "said"),
    [
        (INCOMPLETE, True, "capture_incomplete"),
        (INCOMPLETE, False, "capture_incomplete"),
        (TAMPERED, False, "capture_tampered"),
    ],
)
def test_verification_reads_the_flags_from_the_member(
    tmp_path: Path,
    signer: LocalSigner,
    public_pem: bytes,
    metadata: dict[str, str],
    sealed: bool,
    said: str,
) -> None:
    capsule = flagged_capsule(tmp_path / "cap", metadata, sealed=sealed)
    _, path = _export(tmp_path, capsule, signer)
    # The manifest's own list is unsigned: removing it must change nothing.
    text = path.read_text().replace(KEY, "dev.example.removed")
    path.write_text(text)

    report = verify_export_manifest(path, public_pem)

    assert report.status is VerifyStatus.VALID
    assert len(report.flags) == 1 and said in report.flags[0]
    assert report.unsealed == (0 if sealed else 1)


def test_the_command_says_the_flags_and_strict_fails_on_them(
    tmp_path: Path, signer: LocalSigner, public_pem: bytes
) -> None:
    capsule = flagged_capsule(tmp_path / "cap", INCOMPLETE, sealed=False)
    _, path = _export(tmp_path, capsule, signer)
    pub = tmp_path / "pub.pem"
    pub.write_bytes(public_pem)
    args = ["verify", str(path), "--public-key", str(pub)]

    plain = CliRunner().invoke(app, args)
    strict = CliRunner().invoke(app, [*args, "--strict"])

    said = " ".join(plain.output.split())
    assert plain.exit_code == 0, plain.output
    assert "capture_incomplete" in said and "1 of 1 members carry no seal" in said
    assert strict.exit_code == 1, strict.output
    assert "capture flag" in " ".join(strict.output.split())


def test_export_blob_prints_the_flags(tmp_path: Path) -> None:
    capsule = flagged_capsule(tmp_path / "cap", INCOMPLETE, sealed=False)

    done = CliRunner().invoke(
        app, ["export-blob", "--dest", str(tmp_path / "dest"), "-c", str(capsule)]
    )

    assert done.exit_code == 0, done.output
    assert "capture_incomplete" in done.output
