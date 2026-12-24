# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""The ``golden-capsule`` oracle steps must fail on a skipped, xfailed or xpassed test.

The replay-fidelity modules ``importorskip`` optional clients and some scenarios skip when a tool
is missing, so a dependency drift would otherwise shrink the gate and still turn it green. The
guard is a ``grep`` over the pytest log inside the workflow step; nothing else checks it, so a
reworded step could drop it unnoticed. These tests read the step out of ``ci.yml`` and run it
with a stand-in interpreter that prints a chosen pytest summary.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
ORACLE_STEP = "Replay fidelity oracles and the default-level replay limitation"
MCP_STEP = "MCP evidence server conformance, from the wheel"

needs_bash = pytest.mark.skipif(
    shutil.which("bash") is None or shutil.which("grep") is None or shutil.which("tee") is None,
    reason="needs bash, grep and tee",
)


def _job() -> dict[str, Any]:
    doc = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    job: dict[str, Any] = doc["jobs"]["golden-capsule"]
    return job


def _step(name: str) -> dict[str, Any]:
    matches = [s for s in _job()["steps"] if str(s.get("name", "")).startswith(name)]
    assert len(matches) == 1, f"expected one step named {name!r}"
    step: dict[str, Any] = matches[0]
    return step


def test_neither_the_job_nor_the_oracle_steps_can_be_made_non_blocking() -> None:
    assert "continue-on-error" not in _job()
    for name in (ORACLE_STEP, MCP_STEP):
        step = _step(name)
        assert "continue-on-error" not in step, name
        assert "if" not in step, f"{name}: a conditional step can be skipped into a green job"


def test_the_oracle_step_tests_the_wheel_and_the_whole_fidelity_corpus() -> None:
    run = str(_step(ORACLE_STEP)["run"])
    assert "set -o pipefail" in run, "a pytest failure must survive the pipe into tee"
    assert "-o pythonpath=tests" in run, "src/ must not shadow the installed wheel"
    assert "-rsx" in run, "skips and xfails must be listed in the log"
    for selection in (
        "tests/replay/fidelity",
        "tests/test_golden_capsule_compat.py",
        "tests/evidence/test_ray_attempts_golden.py",
        "tests/test_example_evidence_lab_walkthrough.py::"
        "test_mocked_replay_of_a_default_level_capsule_never_reports_success",
    ):
        assert selection in run, selection


def test_the_mcp_conformance_step_carries_the_same_guard() -> None:
    run = str(_step(MCP_STEP)["run"])
    assert "set -o pipefail" in run
    assert "tests/mcp_evidence_server" in run
    assert "-rsx" in run
    assert "grep -qE '[0-9]+ (skipped|xfailed|xpassed)'" in run
    assert "exit 1" in run


def _run_oracle_step(tmp_path: Path, summary: str, exit_code: int) -> tuple[Any, list[str]]:
    """Run the real step script with a stand-in for the wheel venv's ``python``."""
    python = tmp_path / "golden-venv" / "bin" / "python"
    python.parent.mkdir(parents=True)
    argv = tmp_path / "argv.txt"
    python.write_text(
        f'#!/bin/sh\nprintf \'%s\\n\' "$@" > "{argv}"\nprintf \'%s\\n\' "{summary}"\nexit {exit_code}\n',
        encoding="utf-8",
    )
    python.chmod(0o755)
    wrapper = tmp_path / "scripts" / "loopback_only.sh"  # the isolation is tested on its own
    wrapper.parent.mkdir()
    wrapper.write_text('#!/bin/sh\nexec "$@"\n', encoding="utf-8")
    wrapper.chmod(0o755)
    done = subprocess.run(
        ["bash", "-e", "-c", str(_step(ORACLE_STEP)["run"])],
        cwd=tmp_path,
        env={"PATH": "/usr/bin:/bin", "RUNNER_TEMP": str(tmp_path)},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    return done, argv.read_text(encoding="utf-8").splitlines() if argv.exists() else []


@needs_bash
def test_a_clean_run_passes_the_step(tmp_path: Path) -> None:
    done, argv = _run_oracle_step(tmp_path, "412 passed in 61.20s", 0)
    assert done.returncode == 0, done.stdout + done.stderr
    assert argv[:2] == ["-m", "pytest"], argv  # the guard ran after the real invocation
    assert "tests/replay/fidelity" in argv


@needs_bash
@pytest.mark.parametrize(
    "summary",
    [
        "411 passed, 1 skipped in 61.20s",
        "412 passed, 3 xfailed in 61.20s",
        "412 passed, 1 xpassed in 61.20s",
        "400 passed, 12 skipped, 1 xfailed in 61.20s",
        "1 skipped in 0.10s",
    ],
)
def test_any_skip_xfail_or_xpass_fails_the_step_even_when_pytest_exits_zero(
    tmp_path: Path, summary: str
) -> None:
    done, _ = _run_oracle_step(tmp_path, summary, 0)
    assert done.returncode != 0, f"{summary!r} turned the gate green"
    assert "must all run" in done.stdout + done.stderr


@needs_bash
@pytest.mark.parametrize(
    ("summary", "code"), [("3 failed, 409 passed in 61.20s", 1), ("no tests ran", 5)]
)
def test_a_failing_or_empty_pytest_run_fails_the_step(
    tmp_path: Path, summary: str, code: int
) -> None:
    done, _ = _run_oracle_step(tmp_path, summary, code)
    assert done.returncode != 0, f"pytest exit {code} ({summary!r}) was swallowed by the pipe"
