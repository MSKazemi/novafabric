"""The modules of the coverage rule import in a fresh process, whichever comes first."""

from __future__ import annotations

import subprocess
import sys

import pytest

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


@pytest.mark.parametrize("module", MODULES)
def test_module_imports_first(module: str) -> None:
    done = subprocess.run(
        [sys.executable, "-c", f"import {module}"], capture_output=True, text=True, timeout=120
    )

    assert done.returncode == 0, done.stderr[-800:]
