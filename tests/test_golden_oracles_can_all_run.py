"""The golden job allows no skip in ``tests/replay/fidelity``: it installs what they import."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
#: Import name -> distribution name, where they differ.
DISTRIBUTIONS = {"agents": "openai-agents", "langchain_core": "langchain-core",
                 "google.adk": "google-adk"}
#: Installed because a named one depends on it.
DEPENDENCIES = {"httpx"}  # openai


def test_every_optional_import_of_an_oracle_is_installed_by_the_golden_job() -> None:
    workflow = (ROOT / ".github/workflows/ci.yml").read_text()
    job = workflow.split("\n  golden-capsule:", 1)[1]
    install = job.split('--python "$RUNNER_TEMP/golden-venv/bin/python"', 1)[1]
    installed = set(install.split("- name:", 1)[0].split())
    wanted = {
        name
        for path in (ROOT / "tests/replay/fidelity").glob("*.py")
        for name in re.findall(r"""importorskip\(["']([\w.]+)""", path.read_text())
    }

    assert wanted, "the pattern no longer finds the optional imports"
    assert {DISTRIBUTIONS.get(n, n) for n in wanted} - installed - DEPENDENCIES == set()
