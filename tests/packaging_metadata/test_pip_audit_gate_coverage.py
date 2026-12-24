"""The pip-audit gate (scripts/pip_audit_gate.py) passes only an audit that looked at everything."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

GATE = Path(__file__).resolve().parents[2] / "scripts" / "pip_audit_gate.py"


def _run(tmp_path: Path, dependencies: list[dict[str, object]]) -> subprocess.CompletedProcess[str]:
    report = tmp_path / "report.json"
    report.write_text(json.dumps({"dependencies": dependencies}), encoding="utf-8")
    waivers = tmp_path / "waivers.toml"
    waivers.write_text("", encoding="utf-8")
    argv = [sys.executable, str(GATE), "--report", str(report), "--waivers", str(waivers)]
    return subprocess.run(argv, capture_output=True, text=True, check=False)


def test_an_audit_of_every_package_passes(tmp_path: Path) -> None:
    proc = _run(tmp_path, [{"name": "attrs", "version": "1.0", "vulns": []}])
    assert proc.returncode == 0, proc.stderr


@pytest.mark.parametrize(
    ("dependencies", "message"),
    [
        ([], "nothing was audited"),
        (
            [
                {"name": "attrs", "version": "1.0", "vulns": []},
                {"name": "private-pkg", "skip_reason": "Dependency not found on PyPI"},
            ],
            "private-pkg: Dependency not found on PyPI",
        ),
    ],
)
def test_an_incomplete_audit_fails(
    tmp_path: Path, dependencies: list[dict[str, object]], message: str
) -> None:
    proc = _run(tmp_path, dependencies)
    assert proc.returncode == 2, proc.stdout
    assert message in proc.stderr
