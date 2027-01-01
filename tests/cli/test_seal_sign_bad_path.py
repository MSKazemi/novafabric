"""``nova seal sign`` on a path it cannot read: a message, not a traceback."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app


@pytest.mark.parametrize("backend", ["local", "sigstore"])
def test_a_capsule_directory_is_named_and_refused(tmp_path: Path, backend: str) -> None:
    result = CliRunner().invoke(app, ["seal", "sign", str(tmp_path), "--backend", backend])
    assert isinstance(result.exception, SystemExit), result.exception
    assert result.exit_code == 1
    said = "".join(result.output.split())
    assert "capsule.yaml" in said and "nothingwassigned" in said


def test_a_long_inline_manifest_is_read_as_json() -> None:
    # Longer than a file name may be: Path.exists raised on it before Python 3.14.
    manifest = '{"note": "' + "a" * 400 + '"}'
    result = CliRunner().invoke(app, ["seal", "sign", manifest, "--backend", "local"])
    assert result.exit_code == 2, result.output
    assert "notimplemented" in "".join(result.output.split())
