"""A manifest nested too deeply to parse is reported like any unreadable one."""

from __future__ import annotations

from pathlib import Path

from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.evidence.signing import generate_keypair
from novafabric.export_blob.models import MANIFEST_FILENAME
from novafabric.export_blob.service import VerifyStatus, verify_export_manifest


def _nested(tmp_path: Path) -> Path:
    manifest = tmp_path / MANIFEST_FILENAME
    manifest.write_text("[" * 100_000 + "]" * 100_000)
    return manifest


def test_verify_reports_invalid(tmp_path: Path) -> None:
    report = verify_export_manifest(_nested(tmp_path), b"unused")

    assert report.status is VerifyStatus.INVALID
    assert "manifest unreadable/invalid" in report.problems[0]


def test_nova_verify_exits_cleanly(tmp_path: Path) -> None:
    _priv, pub = generate_keypair(tmp_path / "keys")

    result = CliRunner().invoke(
        app, ["verify", str(_nested(tmp_path)), "--public-key", str(pub)]
    )

    assert result.exit_code != 0
    assert isinstance(result.exception, SystemExit), repr(result.exception)
