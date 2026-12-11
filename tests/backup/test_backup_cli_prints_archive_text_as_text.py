"""``nova backup verify`` and ``nova restore`` print archive text as text, not Rich markup.

A backup set's member paths, set id and profile come from its manifest, which
anyone can write: an unsigned set verifies, and a signed one is checked against
the key it carries. Both commands interpolated them into Rich markup, so a member
path containing ``[/]`` crashed the report with ``MarkupError`` (a traceback in
place of the refusal), and ``[link=…]`` or ``[red]`` would have rendered as markup.
"""

from __future__ import annotations

import hashlib
import io
import json
import tarfile
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.backup.models import PROFILE_LOCAL_FULL, BackupManifest, BackupMember
from novafabric.cli.main import app

runner = CliRunner()

#: A stray closing tag: Rich raises MarkupError on it when it is parsed as markup.
MARKER = "x[/]y"


@pytest.fixture(autouse=True)
def _isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[str]:
    monkeypatch.setenv("HOME", str(tmp_path / "user-home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg-data"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit" / "audit.jsonl"))
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)
    alerts: list[str] = []
    monkeypatch.setattr(
        "novafabric.events.sources.emit_backup_failed_alert",
        lambda **kw: alerts.append(kw["reason"]),
    )
    return alerts


def _member(path: str, data: bytes) -> BackupMember:
    return BackupMember(
        path=path, sha256=hashlib.sha256(data).hexdigest(), size_bytes=len(data), kind="config"
    )


def _crafted_set(
    tmp_path: Path, members: list[BackupMember], files: dict[str, bytes], set_id: str
) -> Path:
    manifest = BackupManifest(
        set_id=set_id,
        created_at="2026-12-11T00:00:00+00:00",
        nova_version="0.0.0-test",
        profile=PROFILE_LOCAL_FULL,
        members=members,
    )
    raw_manifest = json.dumps(manifest.model_dump(mode="json")).encode()
    archive = tmp_path / "crafted.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        for name, data in {"manifest.json": raw_manifest, **files}.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return archive


def _assert_clean_exit_1(result: object) -> None:
    # Exit 1 alone also means a traceback: require the command's own Exit.
    assert result.exit_code == 1, result.output  # type: ignore[attr-defined]
    assert isinstance(result.exception, SystemExit), result.exception  # type: ignore[attr-defined]


def test_verify_prints_a_missing_member_path_literally(tmp_path: Path) -> None:
    listed = f"{MARKER}.txt"  # listed in the manifest, absent from the archive
    archive = _crafted_set(tmp_path, [_member(listed, b"data")], {}, set_id="01HZZZZZZZZZZZZZZZZZZZZZZZ")

    result = runner.invoke(app, ["backup", "verify", str(archive)])

    _assert_clean_exit_1(result)
    assert listed in result.output
    assert "FAILED" in result.output


def test_verify_prints_the_set_id_literally(tmp_path: Path) -> None:
    data = b"telemetry: false\n"
    archive = _crafted_set(
        tmp_path,
        [_member("config.redacted.yaml", data)],
        {"config.redacted.yaml": data},
        set_id=f"[red]{MARKER}",
    )

    result = runner.invoke(app, ["backup", "verify", str(archive)])

    assert result.exit_code == 0, result.output
    assert f"[red]{MARKER}" in result.output  # shown as typed, not styled away


def test_restore_prints_a_refused_member_path_literally(
    tmp_path: Path, _isolated: list[str]
) -> None:
    unsafe = f"{MARKER}/../escape.txt"
    archive = _crafted_set(
        tmp_path, [_member(unsafe, b"evil")], {unsafe: b"evil"}, set_id="01HZZZZZZZZZZZZZZZZZZZZZZZ"
    )
    home = tmp_path / "restored"

    result = runner.invoke(app, ["restore", str(archive), "--home", str(home)])

    _assert_clean_exit_1(result)
    assert "traversal" in result.output
    assert MARKER in result.output
    assert len(_isolated) == 1  # the failure alert still fires once
    assert not home.exists()
