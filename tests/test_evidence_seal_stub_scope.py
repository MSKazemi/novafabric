"""The evidence tests' seal stub reaches every evidence test, in any argument order."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

_REPO = Path(__file__).resolve().parents[1]

#: A file directly under ``tests/`` between two evidence files. pytest then collects
#: ``tests`` again and builds a second node for ``tests/evidence``.
_FILES = (
    "tests/evidence/test_admissibility.py",
    "tests/test_bounded_yaml.py",
    "tests/evidence/test_certificate_requires_measured_comparison.py",
)


def test_an_evidence_file_named_after_a_file_outside_still_gets_the_stub() -> None:
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTEST_")}

    run = subprocess.run(
        [sys.executable, "-m", "pytest", *_FILES, "-q", "-p", "no:cacheprovider"],
        cwd=_REPO, env=env, capture_output=True, text=True, timeout=600,
    )

    assert run.returncode == 0, run.stdout[-3000:] + run.stderr[-1000:]
