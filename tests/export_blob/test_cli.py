"""CLI smoke tests: ``nova export-blob`` + ``nova verify <export-manifest.json>``."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from export_blob.helpers import make_capsule
from novafabric.capture import _run_lock
from novafabric.cli.main import app
from novafabric.evidence.signing import generate_keypair
from novafabric.export_blob.models import MANIFEST_FILENAME

runner = CliRunner()


def _keys(tmp_path: Path) -> tuple[Path, Path]:
    return generate_keypair(tmp_path / "keys")


class TestExportBlobCli:
    def test_export_then_verify_round_trip(self, capsule_root: Path, tmp_path: Path) -> None:
        capsule = make_capsule(capsule_root, "run-a")
        priv, pub = _keys(tmp_path)
        dest = tmp_path / "out"

        result = runner.invoke(
            app,
            [
                "export-blob",
                "--dest",
                str(dest),
                "--capsule",
                str(capsule),
                "--key",
                str(priv),
            ],
        )
        assert result.exit_code == 0, result.output
        assert "Exported 1 capsule(s)" in result.output
        manifest = dest / MANIFEST_FILENAME
        assert manifest.is_file()

        verify = runner.invoke(
            app, ["verify", str(manifest), "--public-key", str(pub)]
        )
        assert verify.exit_code == 0, verify.output
        assert "VALID" in verify.output

    def test_verify_detects_tamper(self, capsule_root: Path, tmp_path: Path) -> None:
        capsule = make_capsule(capsule_root, "run-a")
        priv, pub = _keys(tmp_path)
        dest = tmp_path / "out"
        runner.invoke(
            app,
            ["export-blob", "--dest", str(dest), "-c", str(capsule), "--key", str(priv)],
        )
        manifest = dest / MANIFEST_FILENAME
        raw = json.loads(manifest.read_text())
        raw["count"] = 2
        raw["members"].append(dict(raw["members"][0], capsule_id="ghost"))
        manifest.write_text(json.dumps(raw))

        verify = runner.invoke(app, ["verify", str(manifest), "--public-key", str(pub)])
        assert verify.exit_code == 1
        assert "INVALID" in verify.output

    def test_verify_requires_public_key(self, capsule_root: Path, tmp_path: Path) -> None:
        capsule = make_capsule(capsule_root, "run-a")
        priv, _pub = _keys(tmp_path)
        dest = tmp_path / "out"
        runner.invoke(
            app,
            ["export-blob", "--dest", str(dest), "-c", str(capsule), "--key", str(priv)],
        )
        verify = runner.invoke(app, ["verify", str(dest / MANIFEST_FILENAME)])
        assert verify.exit_code == 1
        assert "--public-key" in verify.output

    def test_out_and_public_key_out(self, capsule_root: Path, tmp_path: Path) -> None:
        capsule = make_capsule(capsule_root, "run-a")
        priv, pub = _keys(tmp_path)
        dest = tmp_path / "out"
        manifest_copy = tmp_path / "copy" / "manifest.json"
        pub_out = tmp_path / "copy" / "export.pub.pem"
        result = runner.invoke(
            app,
            [
                "export-blob",
                "--dest",
                str(dest),
                "-c",
                str(capsule),
                "--key",
                str(priv),
                "--out",
                str(manifest_copy),
                "--public-key-out",
                str(pub_out),
            ],
        )
        assert result.exit_code == 0, result.output
        assert json.loads(manifest_copy.read_text())["count"] == 1
        assert pub_out.read_bytes() == pub.read_bytes()

    def test_selection_error_exits_nonzero(self, tmp_path: Path) -> None:
        priv, _ = _keys(tmp_path)
        (tmp_path / "empty").mkdir()
        result = runner.invoke(
            app,
            [
                "export-blob",
                "--dest",
                str(tmp_path / "out"),
                "-c",
                "does-not-exist",
                "--capsule-dir",
                str(tmp_path / "empty"),
                "--key",
                str(priv),
            ],
        )
        assert result.exit_code == 1
        assert "not a valid capsule" in result.output

    def test_gcs_dest_reports_planned(self, capsule_root: Path, tmp_path: Path) -> None:
        capsule = make_capsule(capsule_root, "run-a")
        priv, _ = _keys(tmp_path)
        result = runner.invoke(
            app,
            ["export-blob", "--dest", "gcs://bucket/x", "-c", str(capsule), "--key", str(priv)],
        )
        assert result.exit_code == 1
        assert "planned" in result.output

    def test_time_range_scan_via_capsule_dir(self, capsule_root: Path, tmp_path: Path) -> None:
        make_capsule(capsule_root, "old", created_at="2026-01-01T00:00:00Z")
        make_capsule(capsule_root, "new", created_at="2026-07-10T00:00:00Z")
        priv, pub = _keys(tmp_path)
        dest = tmp_path / "out"
        result = runner.invoke(
            app,
            [
                "export-blob",
                "--dest",
                str(dest),
                "--capsule-dir",
                str(capsule_root),
                "--since",
                "2026-07-01T00:00:00Z",
                "--key",
                str(priv),
            ],
        )
        assert result.exit_code == 0, result.output
        raw = json.loads((dest / MANIFEST_FILENAME).read_text())
        assert [m["capsule_id"] for m in raw["members"]] == ["new"]
        assert raw["query"] == "created_at >= '2026-07-01T00:00:00Z'"

    def test_nova_verify_capsule_dir_path_unchanged(self, tmp_path: Path) -> None:
        """Regression: directories still take the NovaSeal capsule path."""
        result = runner.invoke(app, ["verify", str(tmp_path / "missing-capsule")])
        assert result.exit_code == 1
        assert "capsule directory not found" in result.output


def _lost_manifest(capsule_root: Path, run_id: str, holds: str) -> Path:
    """A capsule that lost its capsule.yaml and keeps *holds*."""
    capsule = make_capsule(capsule_root, run_id)
    (capsule / "capsule.yaml").unlink()
    (capsule / "redaction-proof.json").unlink()
    if holds == ".seal":
        (capsule / ".seal").mkdir()
    else:
        (capsule / holds).write_text("")
    return capsule


@pytest.mark.parametrize("holds", [".seal", "model-calls.jsonl", "lineage.jsonl"])
@pytest.mark.parametrize("window", [["--since", "2026-01-01"], []])
def test_a_scan_names_a_capsule_that_lost_its_manifest_and_does_not_succeed(
    capsule_root: Path, tmp_path: Path, holds: str, window: list[str]
) -> None:
    make_capsule(capsule_root, "run-good")
    _lost_manifest(capsule_root, "run-damaged", holds)
    # Plainly not capsules: they stay ignored.
    (capsule_root / "empty").mkdir()
    (capsule_root / "notes").mkdir()
    (capsule_root / "notes" / "readme.txt").write_text("x")
    priv, pub = _keys(tmp_path)
    dest = tmp_path / "out"

    result = runner.invoke(
        app,
        ["export-blob", "--dest", str(dest), "--capsule-dir", str(capsule_root),
         "--key", str(priv), *window],
    )

    assert result.exit_code == 1, result.output
    said = " ".join(result.output.split())
    assert "Exported 1 capsule(s)" in said
    assert "run-damaged" in said and "capsule.yaml" in said
    assert "✓" not in said
    assert "empty" not in said and "notes" not in said
    manifest = json.loads((dest / MANIFEST_FILENAME).read_text())
    assert [m["capsule_id"] for m in manifest["members"]] == ["run-good"]
    assert manifest["extensions"]["dev.novafabric.left_out"] == [
        {"directory": "run-damaged", "reason": "no capsule.yaml"}
    ]
    # The batch that was written is still intact, and says what it does not hold.
    verify = runner.invoke(
        app, ["verify", str(dest / MANIFEST_FILENAME), "--public-key", str(pub)]
    )
    assert verify.exit_code == 0, verify.output
    assert "run-damaged" in verify.output


def test_a_scan_of_whole_capsules_records_nothing_left_out(
    capsule_root: Path, tmp_path: Path
) -> None:
    make_capsule(capsule_root, "run-good")
    (capsule_root / "empty").mkdir()
    priv, _pub = _keys(tmp_path)
    dest = tmp_path / "out"
    result = runner.invoke(
        app,
        ["export-blob", "--dest", str(dest), "--capsule-dir", str(capsule_root),
         "--key", str(priv)],
    )
    assert result.exit_code == 0, result.output
    manifest = json.loads((dest / MANIFEST_FILENAME).read_text())
    assert "dev.novafabric.left_out" not in manifest.get("extensions", {})


def _scan_export(capsule_root: Path, tmp_path: Path) -> tuple[Result, dict[str, object], Path]:
    """A scan export: its result, its manifest and the key that verifies it."""
    priv, pub = _keys(tmp_path)
    dest = tmp_path / "out"
    result = runner.invoke(
        app,
        ["export-blob", "--dest", str(dest), "--capsule-dir", str(capsule_root),
         "--key", str(priv), "--since", "2026-01-01"],
    )
    manifest = json.loads((dest / MANIFEST_FILENAME).read_text())
    return result, manifest, pub


@pytest.mark.skipif(not _run_lock.supported(), reason="needs the capture run lock")
def test_a_running_capture_is_listed_and_the_export_succeeds(
    capsule_root: Path, tmp_path: Path
) -> None:
    make_capsule(capsule_root, "run-good")
    _lost_manifest(capsule_root, "run-live", "trace.jsonl")
    held = _run_lock.take(capsule_root, "run-live")
    try:
        result, manifest, _pub = _scan_export(capsule_root, tmp_path)
    finally:
        _run_lock.release(capsule_root, "run-live", held)

    assert result.exit_code == 0, result.output
    said = " ".join(result.output.split())
    assert "run-live (capture running)" in said and "NOT complete" not in said
    assert manifest["extensions"]["dev.novafabric.left_out"] == [  # type: ignore[index]
        {"directory": "run-live", "reason": "capture running"}
    ]


@pytest.mark.skipif(not _run_lock.supported(), reason="needs the capture run lock")
@pytest.mark.parametrize("case", ["sealed with a held lock", "lock file nothing holds"])
def test_a_sealed_or_stopped_folder_still_fails_the_export(
    capsule_root: Path, tmp_path: Path, case: str
) -> None:
    make_capsule(capsule_root, "run-good")
    sealed = case.startswith("sealed")
    _lost_manifest(capsule_root, "run-damaged", ".seal" if sealed else "trace.jsonl")
    held = None
    if sealed:
        held = _run_lock.take(capsule_root, "run-damaged")
    else:
        _run_lock.lock_path(capsule_root, "run-damaged").write_text("host elsewhere\n")
    try:
        result, _manifest, _pub = _scan_export(capsule_root, tmp_path)
    finally:
        if held is not None:
            _run_lock.release(capsule_root, "run-damaged", held)
    assert result.exit_code == 1, result.output


@pytest.mark.skipif(sys.platform != "linux", reason="a file name that is not UTF-8")
def test_a_folder_name_cannot_forge_output_lines(capsule_root: Path, tmp_path: Path) -> None:
    make_capsule(capsule_root, "run-good")
    for name in ("two\nError: FAKE", os.fsdecode(b"bad\xff")):
        (capsule_root / name).mkdir()
        (capsule_root / name / "trace.jsonl").write_text("")

    result, manifest, pub = _scan_export(capsule_root, tmp_path)
    verify = runner.invoke(
        app, ["verify", str(tmp_path / "out" / MANIFEST_FILENAME), "--public-key", str(pub)]
    )

    assert (result.exit_code, verify.exit_code) == (1, 0), result.output + verify.output
    for output in (result.output, verify.output):
        assert not [line for line in output.splitlines() if line.startswith("Error: FAKE")]
        assert "two?Error: FAKE" in output
    listed = manifest["extensions"]["dev.novafabric.left_out"]  # type: ignore[index]
    assert [r["directory"] for r in listed] == ["bad\\xff", "two\nError: FAKE"]


@pytest.mark.skipif(
    os.name != "posix" or os.geteuid() == 0, reason="needs a folder its owner cannot read"
)
def test_a_folder_that_cannot_be_read_is_named(capsule_root: Path, tmp_path: Path) -> None:
    make_capsule(capsule_root, "run-good")
    closed = make_capsule(capsule_root, "run-closed")
    system = capsule_root / "lost+found"  # a mount point's own closed folder
    system.mkdir()
    closed.chmod(0)
    system.chmod(0)
    try:
        result, manifest, _pub = _scan_export(capsule_root, tmp_path)
    finally:
        closed.chmod(0o700)
        system.chmod(0o700)
    assert result.exit_code == 1, result.output
    assert manifest["extensions"]["dev.novafabric.left_out"] == [  # type: ignore[index]
        {"directory": "run-closed", "reason": "cannot be read"}
    ]


def test_a_local_copy_that_cannot_be_written_is_named(
    capsule_root: Path, tmp_path: Path
) -> None:
    capsule = make_capsule(capsule_root, "run-a")
    priv, _pub = _keys(tmp_path)
    dest = tmp_path / "out"
    folder = tmp_path / "a-folder"
    folder.mkdir()
    plain = tmp_path / "a-file"
    plain.write_text("x")

    result = runner.invoke(
        app,
        [
            "export-blob",
            "--dest",
            str(dest),
            "-c",
            str(capsule),
            "--key",
            str(priv),
            "--out",
            str(folder),
            "--public-key-out",
            str(plain / "pub.pem"),
        ],
    )

    assert isinstance(result.exception, SystemExit), result.exception
    assert result.exit_code == 1, result.output
    assert "Exported 1 capsule(s)" in result.output
    assert "not written: --out" in result.output
    assert "not written: --public-key-out" in result.output
    assert (dest / MANIFEST_FILENAME).is_file()
