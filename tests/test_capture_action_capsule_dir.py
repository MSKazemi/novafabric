"""The capture GitHub Action reports only the capsule its own ``nova capture`` wrote.

``.github/actions/capture/action.yml`` captured into the fixed directory
``$RUNNER_TEMP/novafabric-capsules`` and took the last directory in it as "the" capsule.
RUNNER_TEMP is shared by every step of a job, so a job that used the action twice kept
the first capsule there. When the second ``nova capture`` wrote nothing (a rejected
``--environment`` or ``--timeout``, a start-up failure), the step reported the FIRST
run's capsule as the second run's: its run id, its path, then validated and uploaded it.

These tests execute the real ``run:`` body of the capture step with bash, substituting
the ``${{ … }}`` expressions (in the body and in the step's ``env:``), with a fake
``nova`` on PATH that writes a capsule directory only when told to. No network, no
GitHub, no real NovaFabric.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

ACTION = Path(__file__).resolve().parents[1] / ".github" / "actions" / "capture" / "action.yml"

pytestmark = pytest.mark.skipif(
    shutil.which("bash") is None or shutil.which("mktemp") is None,
    reason="needs bash and mktemp",
)

#: Writes ``<--output-dir>/$FAKE_RUN_ID`` when FAKE_RUN_ID is set, then exits FAKE_RC.
_FAKE_NOVA = """#!/usr/bin/env bash
out=""
while [ "$#" -gt 0 ]; do
  case "$1" in
    --output-dir) out="$2"; shift 2 ;;
    --) break ;;
    *) shift ;;
  esac
done
if [ -n "${FAKE_RUN_ID:-}" ]; then
  mkdir -p "${out}/${FAKE_RUN_ID}"
fi
exit "${FAKE_RC:-0}"
"""

EXPRS = {
    "inputs.environment": "test",
    "inputs.timeout": "",
    "inputs.run": "true",
}


def _capture_step() -> dict[str, Any]:
    steps: list[dict[str, Any]] = yaml.safe_load(ACTION.read_text())["runs"]["steps"]
    for step in steps:
        if step.get("id") == "capture":
            return step
    raise AssertionError("no step with id 'capture'")


def _subst(text: str) -> str:
    for expr, value in EXPRS.items():
        text = text.replace("${{ " + expr + " }}", value)
    assert "${{" not in text, f"unsubstituted expression:\n{text}"
    return text


def _run_capture(
    tmp_path: Path, runner_temp: Path, *, run_id: str, rc: int = 0
) -> tuple[subprocess.CompletedProcess[str], dict[str, str]]:
    step = _capture_step()
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    shim = bindir / "nova"
    shim.write_text(_FAKE_NOVA)
    shim.chmod(0o755)
    work = tmp_path / f"call-{len(list(tmp_path.glob('call-*')))}"
    work.mkdir()
    out, env_file, summary = (work / n for n in ("output", "env", "summary"))
    for f in (out, env_file, summary):
        f.write_text("")
    script = work / "step.sh"
    script.write_text(_subst(step["run"]))
    env = {
        "PATH": f"{bindir}{os.pathsep}{os.environ.get('PATH', '/usr/bin:/bin')}",
        "GITHUB_OUTPUT": str(out),
        "GITHUB_ENV": str(env_file),
        "GITHUB_STEP_SUMMARY": str(summary),
        "RUNNER_TEMP": str(runner_temp),
        "HOME": str(tmp_path),
        "FAKE_RUN_ID": run_id,
        "FAKE_RC": str(rc),
    }
    for key, value in (step.get("env") or {}).items():
        env[str(key)] = _subst(str(value))
    # GitHub runs composite `shell: bash` steps as `bash --noprofile --norc -eo pipefail`.
    proc = subprocess.run(
        ["bash", "--noprofile", "--norc", "-eo", "pipefail", str(script)],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    kv: dict[str, str] = {}
    for line in out.read_text().splitlines():
        if "=" in line:
            k, _, v = line.partition("=")
            kv[k] = v
    return proc, kv


def test_single_use_reports_its_own_capsule(tmp_path: Path) -> None:
    runner_temp = tmp_path / "runner-temp"
    runner_temp.mkdir()
    proc, kv = _run_capture(tmp_path, runner_temp, run_id="01HFIRST")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert kv["run-id"] == "01HFIRST"
    assert kv["status"] == "success"
    capsule = Path(kv["capsule-path"])
    assert capsule.name == "01HFIRST"
    assert capsule.is_dir()
    assert capsule.parent.parent == runner_temp


def test_second_use_that_writes_no_capsule_does_not_report_the_first(tmp_path: Path) -> None:
    """The defect: the second call used to report 01HFIRST as its own capsule."""
    runner_temp = tmp_path / "runner-temp"
    runner_temp.mkdir()
    first, kv1 = _run_capture(tmp_path, runner_temp, run_id="01HFIRST")
    assert first.returncode == 0, first.stdout + first.stderr
    assert kv1["run-id"] == "01HFIRST"

    # `nova capture` rejects its arguments (exit 2) before writing anything.
    second, kv2 = _run_capture(tmp_path, runner_temp, run_id="", rc=2)
    assert second.returncode == 1
    assert "::error title=No capsule::" in second.stdout
    assert "run-id" not in kv2
    assert "capsule-path" not in kv2
    # The first capsule is untouched.
    assert Path(kv1["capsule-path"]).is_dir()


def test_two_uses_each_report_their_own_capsule_whatever_the_id_order(
    tmp_path: Path,
) -> None:
    """Edge: a second run id that sorts BEFORE the first was hidden by `sort | tail`."""
    runner_temp = tmp_path / "runner-temp"
    runner_temp.mkdir()
    first, kv1 = _run_capture(tmp_path, runner_temp, run_id="01HZZZZ")
    second, kv2 = _run_capture(tmp_path, runner_temp, run_id="01HAAAA", rc=3)
    assert first.returncode == 0, first.stdout + first.stderr
    assert second.returncode == 0, second.stdout + second.stderr
    assert kv1["run-id"] == "01HZZZZ"
    assert kv2["run-id"] == "01HAAAA"
    assert kv2["status"] == "failure"
    assert kv2["exit-code"] == "3"
    assert Path(kv1["capsule-path"]).parent != Path(kv2["capsule-path"]).parent


def test_unwritable_runner_temp_fails_with_an_error(tmp_path: Path) -> None:
    """Failure case: no directory can be made, so the step fails and reports no capsule."""
    proc, kv = _run_capture(tmp_path, tmp_path / "does-not-exist", run_id="01HFIRST")
    assert proc.returncode == 1
    assert "::error title=No capsule directory::" in proc.stdout
    assert "run-id" not in kv
