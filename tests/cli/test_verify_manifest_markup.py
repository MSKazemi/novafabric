"""``nova verify`` on an export manifest prints paths and problems as written."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.export_blob import service

runner = CliRunner()

TAG = "x[/b]"


def _manifest(directory: Path) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "manifest.json"
    path.write_text(json.dumps({"export_id": "e", "batch_digest": "d"}))
    return path


def _verify(*args: str) -> Any:
    result = runner.invoke(app, ["verify", *args], env={"COLUMNS": "400"})
    assert result.exception is None or isinstance(result.exception, SystemExit), repr(
        result.exception
    )
    assert result.exit_code == 1, result.output
    return result


def test_problems_and_manifest_path_are_printed_as_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _report(*args: Any, **kwargs: Any) -> service.VerifyReport:
        return service.VerifyReport(
            status=service.VerifyStatus.INCOMPLETE, problems=[f"missing member {TAG}"]
        )

    monkeypatch.setattr(service, "verify_export_manifest", _report)
    key = tmp_path / "key.pem"
    key.write_text("k")
    manifest = _manifest(tmp_path / TAG)

    result = _verify(str(manifest), "--public-key", str(key))

    assert f"missing member {TAG}" in result.output
    assert str(manifest) in result.output.replace("\n", "")


def test_unreadable_public_key_path_is_printed_as_written(tmp_path: Path) -> None:
    manifest = _manifest(tmp_path / "m")
    result = _verify(str(manifest), "--public-key", str(tmp_path / TAG))
    assert TAG in result.output
