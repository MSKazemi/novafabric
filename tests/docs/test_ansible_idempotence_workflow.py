"""Guard for the Ansible second-run idempotence job (#235, experimental).

The job itself cannot run in the test suite (it needs Docker and systemd). These
checks pin its shape so it cannot silently stop asserting ``changed=0``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "ansible-idempotence.yml"
SCRIPT = ROOT / "deploy" / "ansible" / "ci" / "idempotence.sh"
JOB = "idempotence"


class IdempotenceGuardError(AssertionError):
    """The idempotence job or its script no longer proves what it claims."""


def check_workflow(doc: Any) -> None:
    """Raise IdempotenceGuardError unless ``doc`` has a well-formed idempotence job."""
    if not isinstance(doc, dict):
        raise IdempotenceGuardError("workflow is not a mapping")
    jobs = doc.get("jobs")
    if not isinstance(jobs, dict) or JOB not in jobs:
        raise IdempotenceGuardError(f"job {JOB!r} is missing")
    job = jobs[JOB]
    if "MSKazemi/novafabric" not in str(job.get("if", "")):
        raise IdempotenceGuardError("job lacks the public-repository guard")
    if not isinstance(job.get("timeout-minutes"), int):
        raise IdempotenceGuardError("job has no timeout")
    runs = [s.get("run", "") for s in job.get("steps", []) if isinstance(s, dict)]
    if not any("deploy/ansible/ci/idempotence.sh" in r for r in runs):
        raise IdempotenceGuardError("no step runs deploy/ansible/ci/idempotence.sh")


def check_script(text: str) -> None:
    """Raise IdempotenceGuardError unless the script plays twice and checks changed=0."""
    plays = [
        ln
        for ln in text.splitlines()
        if ln.strip() == "run_play | tee \"$workdir/run1.log\""
        or ln.strip() == "run_play | tee \"$workdir/run2.log\""
    ]
    if len(plays) != 2:
        raise IdempotenceGuardError(f"expected two play runs, found {len(plays)}")
    if "changed=0" not in text:
        raise IdempotenceGuardError("script never checks changed=0")
    if "failed=0" not in text:
        raise IdempotenceGuardError("script never checks failed=0")
    if 'parse_recap "$workdir/run2.log"' not in text:
        raise IdempotenceGuardError("recap check does not read the second run")
    if "exit 1" not in text:
        raise IdempotenceGuardError("script has no failing exit")


GOOD_WORKFLOW = {
    "jobs": {
        JOB: {
            "if": "github.repository == 'MSKazemi/novafabric'",
            "timeout-minutes": 20,
            "steps": [{"run": "bash deploy/ansible/ci/idempotence.sh"}],
        }
    }
}


def test_real_workflow_has_the_job() -> None:
    check_workflow(yaml.safe_load(WORKFLOW.read_text(encoding="utf-8")))


def test_real_script_runs_twice_and_checks_changed_zero() -> None:
    check_script(SCRIPT.read_text(encoding="utf-8"))


def test_script_is_executable_bash() -> None:
    assert SCRIPT.read_text(encoding="utf-8").startswith("#!/usr/bin/env bash")


def test_fixture_good_workflow_passes() -> None:
    check_workflow(GOOD_WORKFLOW)


@pytest.mark.parametrize(
    "doc",
    [
        None,
        [],
        {},
        {"jobs": {}},
        {"jobs": {"lint": GOOD_WORKFLOW["jobs"][JOB]}},  # missing job
        {"jobs": {JOB: {**GOOD_WORKFLOW["jobs"][JOB], "if": ""}}},  # no repo guard
        {"jobs": {JOB: {**GOOD_WORKFLOW["jobs"][JOB], "timeout-minutes": "x"}}},
        {"jobs": {JOB: {**GOOD_WORKFLOW["jobs"][JOB], "steps": [{"run": "echo hi"}]}}},
        {"jobs": {JOB: {**GOOD_WORKFLOW["jobs"][JOB], "steps": ["not-a-mapping"]}}},
    ],
)
def test_bad_workflows_are_rejected(doc: Any) -> None:
    with pytest.raises(IdempotenceGuardError):
        check_workflow(doc)


def _good_script() -> str:
    return SCRIPT.read_text(encoding="utf-8")


def test_single_run_is_rejected() -> None:
    text = _good_script().replace('run_play | tee "$workdir/run2.log"', "true")
    with pytest.raises(IdempotenceGuardError, match="two play runs"):
        check_script(text)


def test_missing_changed_zero_is_rejected() -> None:
    text = _good_script().replace("changed=0", "changed=9")
    with pytest.raises(IdempotenceGuardError, match="changed=0"):
        check_script(text)


def test_missing_failed_zero_is_rejected() -> None:
    text = _good_script().replace("failed=0", "failed=9")
    with pytest.raises(IdempotenceGuardError, match="failed=0"):
        check_script(text)


def test_recap_read_from_first_run_is_rejected() -> None:
    text = _good_script().replace('parse_recap "$workdir/run2.log"', 'parse_recap "$workdir/run1.log"')
    with pytest.raises(IdempotenceGuardError, match="second run"):
        check_script(text)


def test_script_without_failing_exit_is_rejected() -> None:
    text = _good_script().replace("exit 1", "exit 0")
    with pytest.raises(IdempotenceGuardError, match="failing exit"):
        check_script(text)
