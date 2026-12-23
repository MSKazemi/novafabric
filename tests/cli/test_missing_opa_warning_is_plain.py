"""The CLI says that ``opa`` is missing in one plain line.

Bug: ``nova export-evidence`` without OPA printed Python's own warning format, a
path inside the installed package, ``UserWarning:`` and a line of source code.

A subprocess, because pytest captures warnings before anything formats them.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from novafabric.cli.main import _format_warning


def test_other_warnings_keep_pythons_format() -> None:
    text = _format_warning(UserWarning("x"), UserWarning, "f.py", 3, "code()")

    assert text.startswith("f.py:3: UserWarning: x")


def _nova(env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "novafabric.cli.main", *args],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=300,
    )


@pytest.mark.parametrize(
    ("configured", "exit_code", "says"),
    [
        (False, 0, "warning: opa binary not found — policy gates disabled"),
        (True, 1, "warning: NOVAFABRIC_POLICY_BUNDLE_PATH is set"),
    ],
)
def test_export_without_opa_warns_in_one_plain_line(
    tmp_path: Path, configured: bool, exit_code: int, says: str
) -> None:
    home = tmp_path / "home"
    env = {k: v for k, v in os.environ.items() if not k.startswith("NOVAFABRIC_")}
    env.pop("PYTHONWARNINGS", None)
    env.update(NOVAFABRIC_HOME=str(home), PYTHONIOENCODING="utf-8")
    captured = _nova(env, "capture", "--", sys.executable, "-c", "pass")
    assert captured.returncode == 0, captured.stderr
    (capsule,) = (home / "capsules").iterdir()
    key = tmp_path / "signing_key.pem"
    key.write_bytes(
        Ed25519PrivateKey.generate().private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    no_opa = tmp_path / "empty-path"
    no_opa.mkdir()
    env["PATH"] = str(no_opa)
    if configured:
        env["NOVAFABRIC_POLICY_BUNDLE_PATH"] = str(tmp_path)

    result = _nova(
        env,
        "export-evidence", str(capsule), "--key", str(key),
        "--output", str(tmp_path / "bundle.zip"),
    )

    assert result.returncode == exit_code, result.stdout + result.stderr
    lines = [line for line in result.stderr.splitlines() if "opa" in line]
    assert len(lines) == 1, result.stderr
    assert lines[0].startswith(says), result.stderr
    assert "https://www.openpolicyagent.org/docs/latest/#running-opa" in lines[0]
    assert "UserWarning" not in result.stderr
    assert "get_policy_engine" not in result.stderr
    assert "bundle.py" not in result.stderr
