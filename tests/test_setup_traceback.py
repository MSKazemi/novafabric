"""A setup or teardown error is reported with its whole traceback.

pytest drops its own frames from such reports. A ``RuntimeError`` raised inside one of its
context managers then shows only ``contextlib``, which names no cause.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent


@pytest.mark.parametrize("phase", ["setup", "teardown"])
def test_the_unfiltered_traceback_is_reported(phase: str, tmp_path: Path) -> None:
    body = "raise RuntimeError('boom')\n    yield" if phase == "setup" else (
        "yield\n    raise RuntimeError('boom')"
    )
    (tmp_path / "test_inner.py").write_text(
        f"import pytest\n\n@pytest.fixture\ndef broken():\n    {body}\n\n"
        "def test_it(broken):\n    pass\n",
        encoding="utf-8",
    )
    (tmp_path / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    done = subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "_setup_traceback", "-p", "no:cacheprovider"],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(TESTS)},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert "unfiltered traceback" in done.stdout, done.stdout + done.stderr
    # A frame from pytest itself, which the default report leaves out.
    section = done.stdout.split("unfiltered traceback", 1)[1]
    assert f"_pytest{os.sep}" in section and "RuntimeError: boom" in section
