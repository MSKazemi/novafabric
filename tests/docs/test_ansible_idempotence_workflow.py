"""Guard for the Ansible second-run idempotence job (#235, experimental).

The job itself cannot run in the test suite (it needs Docker and systemd). These
checks pin its shape so it cannot silently stop asserting ``changed=0``, and they run
the script's two pure shell helpers (``parse_recap``, ``compare_state``) under bash.

Beyond ``changed=0`` the script proves that the second play preserved what an operator
cares about: a marker file in the data home, the server-generated token, the secrets
file, and the service's main PID (a restart gives a new one), and that ``/readyz`` still
answers. The workflow's only input is the base image, restricted to a short list.
"""

from __future__ import annotations

import re
import subprocess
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
    _check_preservation(text)


def _check_preservation(text: str) -> None:
    """The state snapshot must bracket the second play and be compared afterwards."""
    snap1 = text.find('snapshot_state >"$workdir/state1.txt"')
    play2 = text.find('run_play | tee "$workdir/run2.log"')
    snap2 = text.find('snapshot_state >"$workdir/state2.txt"')
    compare = text.find('compare_state "$workdir/state1.txt" "$workdir/state2.txt"')
    if min(snap1, play2, snap2, compare) < 0:
        raise IdempotenceGuardError("state is not snapshotted and compared around the second run")
    if not snap1 < play2 < snap2 < compare:
        raise IdempotenceGuardError("state snapshots do not bracket the second run in order")
    if "/readyz" not in text:
        raise IdempotenceGuardError("script never checks /readyz after the second run")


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


# ---------------------------------------------------------------- state preservation


def test_script_checks_state_preservation() -> None:
    _check_preservation(_good_script())


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        (
            'compare_state "$workdir/state1.txt" "$workdir/state2.txt"',
            "true",
            "snapshotted and compared",
        ),
        ('snapshot_state >"$workdir/state2.txt"', "true", "snapshotted and compared"),
        ('snapshot_state >"$workdir/state1.txt"', "true", "snapshotted and compared"),
        ("/readyz", "/healthz", "readyz"),
    ],
)
def test_script_without_a_preservation_step_is_rejected(old: str, new: str, message: str) -> None:
    with pytest.raises(IdempotenceGuardError, match=message):
        check_script(_good_script().replace(old, new))


def test_snapshots_taken_out_of_order_are_rejected() -> None:
    first = 'snapshot_state >"$workdir/state1.txt"'
    second = 'snapshot_state >"$workdir/state2.txt"'
    swapped = _good_script().replace(first, "@@").replace(second, first).replace("@@", second)
    with pytest.raises(IdempotenceGuardError, match="in order"):
        check_script(swapped)


def test_snapshot_covers_each_preserved_thing() -> None:
    body = _function("snapshot_state")
    for needle in (
        "/var/lib/novafabric/home/.server-token",
        "/etc/novafabric/secrets.env",
        "MainPID",
        "idempotence-marker",
    ):
        assert needle in body, needle


# ------------------------------------------------- the shell helpers, run under bash


def _function(name: str) -> str:
    text = SCRIPT.read_text(encoding="utf-8")
    match = re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", text, flags=re.MULTILINE | re.DOTALL)
    assert match, f"function {name} not found in {SCRIPT.name}"
    return match.group(0)


def _bash(function: str, name: str, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", "-c", f'set -euo pipefail\n{function}\n{name} "$@"', "bash", *args],
        capture_output=True,
        text=True,
        check=False,
    )


def _recap(host_line: str) -> str:
    return f"TASK [x] ***\nok: [localhost]\n\nPLAY RECAP *****\n{host_line}\n"


RECAP_OK = "localhost : ok=30 changed=0 unreachable=0 failed=0 skipped=2 rescued=0 ignored=0"


@pytest.mark.parametrize(
    ("host_line", "ok"),
    [
        (RECAP_OK, True),
        (RECAP_OK.replace("changed=0", "changed=1"), False),
        (RECAP_OK.replace("changed=0", "changed=10"), False),
        (RECAP_OK.replace("failed=0", "failed=1"), False),
        (RECAP_OK.replace("unreachable=0", "unreachable=1"), False),
        ("", False),
    ],
)
def test_parse_recap(tmp_path: Path, host_line: str, ok: bool) -> None:
    log = tmp_path / "run2.log"
    log.write_text(_recap(host_line), encoding="utf-8")
    result = _bash(_function("parse_recap"), "parse_recap", str(log))
    assert (result.returncode == 0) is ok, result.stderr


STATE = (
    "server_token=" + "a" * 64 + "\n"
    "secrets_env=" + "b" * 64 + "\n"
    "marker=" + "c" * 64 + "\n"
    "main_pid=4242\n"
)


def _states(tmp_path: Path, before: str, after: str) -> subprocess.CompletedProcess[str]:
    first, second = tmp_path / "state1.txt", tmp_path / "state2.txt"
    first.write_text(before, encoding="utf-8")
    second.write_text(after, encoding="utf-8")
    return _bash(_function("compare_state"), "compare_state", str(first), str(second))


def test_compare_state_accepts_identical_snapshots(tmp_path: Path) -> None:
    assert _states(tmp_path, STATE, STATE).returncode == 0


@pytest.mark.parametrize(
    "changed",
    [
        STATE.replace("a" * 64, "d" * 64),  # token regenerated
        STATE.replace("b" * 64, "d" * 64),  # secrets file rewritten
        STATE.replace("c" * 64, "d" * 64),  # data marker lost or changed
        STATE.replace("4242", "4243"),  # service restarted
    ],
)
def test_compare_state_rejects_a_change(tmp_path: Path, changed: str) -> None:
    result = _states(tmp_path, STATE, changed)
    assert result.returncode != 0
    assert "---" in result.stderr  # the diff is shown, not swallowed


def test_compare_state_rejects_a_stopped_service(tmp_path: Path) -> None:
    stopped = STATE.replace("4242", "0")  # systemd reports MainPID=0 for a unit that is not running
    result = _states(tmp_path, stopped, stopped)
    assert result.returncode != 0
    assert "main_pid" in result.stderr


def test_compare_state_accepts_a_digest_that_starts_with_zero(tmp_path: Path) -> None:
    zero = STATE.replace("a" * 64, "0" + "a" * 63)
    assert _states(tmp_path, zero, zero).returncode == 0


@pytest.mark.parametrize("key", ["server_token", "secrets_env", "marker", "main_pid"])
def test_compare_state_rejects_an_empty_value_on_both_sides(tmp_path: Path, key: str) -> None:
    # two equal snapshots that both lack a value prove nothing, so they must fail
    blank = re.sub(rf"^{key}=.*$", f"{key}=", STATE, flags=re.MULTILINE)
    result = _states(tmp_path, blank, blank)
    assert result.returncode != 0
    assert key in result.stderr


def test_compare_state_rejects_an_empty_snapshot(tmp_path: Path) -> None:
    assert _states(tmp_path, "", "").returncode != 0


# ------------------------------------------------------ the workflow's image choice

IMAGES = ("jrei/systemd-ubuntu:24.04", "jrei/systemd-debian:13")


def _dispatch_image() -> dict[str, Any]:
    doc = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    # YAML 1.1 reads the key `on` as True
    triggers = doc.get("on", doc.get(True))
    return triggers["workflow_dispatch"]["inputs"]["image"]


def test_workflow_image_is_a_closed_choice_of_known_images() -> None:
    image = _dispatch_image()
    assert image["type"] == "choice"
    assert tuple(image["options"]) == IMAGES
    assert image["default"] == IMAGES[0]


def test_workflow_passes_the_image_through_the_environment_not_the_shell() -> None:
    doc = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    steps = doc["jobs"][JOB]["steps"]
    step = next(s for s in steps if "idempotence.sh" in s.get("run", ""))
    assert "inputs.image" in step["env"]["IDEMPOTENCE_IMAGE"]
    assert "inputs." not in step["run"], "an input interpolated into a shell line is injectable"


# ------------------------------------------------------- the release the job installs


def test_script_installs_the_newest_released_version_by_default() -> None:
    """A release bump must move this pin, or the job keeps checking an old release."""
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    headings = re.findall(r"^##\s*\[(\d+\.\d+\.\d+)\]", changelog, re.M)
    assert headings, "CHANGELOG.md has no version headings"
    script = _good_script()
    default = re.findall(r'^version="\$\{NOVAFABRIC_VERSION:-([^}"]+)\}"$', script, re.M)
    assert default == [headings[0]], f"bump the NOVAFABRIC_VERSION default in {SCRIPT.name}"
    assert f"release to install (default {headings[0]})" in script, "the usage comment is stale"


def test_the_script_names_and_checks_the_installed_release() -> None:
    """A passing log must say which release it proved, and a different one must fail."""
    script = (Path(__file__).resolve().parents[2] / "deploy/ansible/ci/idempotence.sh").read_text(encoding="utf-8")
    assert "m.version('novafabric')" in script
    assert '[ "$installed" = "$version" ] ||' in script
    assert 'echo "installed: novafabric ${installed}"' in script
