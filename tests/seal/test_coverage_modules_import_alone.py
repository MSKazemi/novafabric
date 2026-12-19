"""The modules of the coverage rule import in a fresh process, whichever comes first."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

import novafabric

MODULES = (
    "novafabric.trust.ledger",
    "novafabric.trust.ledger._anchor",
    "novafabric.evidence",
    "novafabric.evidence.admissibility",
    "novafabric.hitl.consent_attestation",
    "novafabric.compliance.export._seal_guard",
    "novafabric.cli.consent",
    "novafabric.cli.evidence",
    "novafabric.cli.ledger",
)


def _child_env() -> dict[str, str]:
    """The child imports the ``novafabric`` this process does, not an installed one."""
    src = str(Path(novafabric.__file__).parents[1])
    inherited = os.environ.get("PYTHONPATH")
    return {**os.environ, "PYTHONPATH": os.pathsep.join(filter(None, [src, inherited]))}


@pytest.mark.parametrize("module", MODULES)
def test_module_imports_first(module: str) -> None:
    done = subprocess.run(
        [sys.executable, "-c", f"import {module}, novafabric; print(novafabric.__file__)"],
        capture_output=True,
        text=True,
        timeout=120,
        env=_child_env(),
    )

    assert done.returncode == 0, done.stderr[-800:]
    assert Path(done.stdout.strip()) == Path(novafabric.__file__), "another tree was imported"
