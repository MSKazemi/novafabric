"""The capture GitHub Action passes its inputs to bash as data, never as script source.

``.github/actions/capture/action.yml`` pasted ``${{ inputs.environment }}``,
``${{ inputs.timeout }}``, ``${{ inputs.extras }}``, ``${{ inputs.novafabric-version }}``
and ``${{ inputs.artifact-name }}`` straight into its ``run:`` scripts. GitHub substitutes
an expression before bash parses the script, so a value such as ``$(…)`` or one holding a
quote ran as code in the caller's job, with its token and secrets — for example a workflow
that sets ``environment: ${{ github.head_ref }}``. The repository's own workflow rule
(``tests/docs/test_ci_workflow_hardening.py``, rule 9) forbids exactly this; it used to
scan workflows only, so the composite action was never checked. Rule 9 now also scans
composite actions, with ``inputs.run`` below as its one allowlisted entry.

``inputs.run`` is the one deliberate exception: it is the command the caller asks the
action to run, so it is script source by contract.

These tests run the real ``run:`` bodies with bash, the ``${{ … }}`` expressions
substituted in the body and in the step's ``env:`` (as GitHub does), with fake ``nova``
and ``uv`` on PATH that record their arguments. No network, no GitHub.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

ACTION = Path(__file__).resolve().parents[1] / ".github" / "actions" / "capture" / "action.yml"

pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")

_EXPRESSION = re.compile(r"\$\{\{(?P<body>.*?)\}\}", re.DOTALL)
_INPUT = re.compile(r"\binputs\.(?P<name>[A-Za-z0-9_-]+)")

#: (step id or name, input) pairs allowed in a `run:` script, and why.
_ALLOWED = {("capture", "run"): "the command to capture: script source by contract"}

#: Text that runs a command if bash parses it as source, and is inert as data.
_PAYLOAD = '$(touch pwned-subst)"; touch pwned-quote; echo "'

#: Records every argument, one per line; writes a capsule directory under --output-dir.
_FAKE_NOVA = """#!/usr/bin/env bash
printf '%s\\n' "$@" > "${ARGS_LOG}.nova"
out=""
while [ "$#" -gt 0 ]; do
  case "$1" in
    --output-dir) out="$2"; shift 2 ;;
    --) break ;;
    *) shift ;;
  esac
done
if [ -n "${out}" ]; then
  mkdir -p "${out}/01HRUNID"
fi
exit 0
"""

_FAKE_UV = """#!/usr/bin/env bash
printf '%s\\n' "$@" > "${ARGS_LOG}.uv"
exit 0
"""


def _steps() -> list[dict[str, Any]]:
    steps: list[dict[str, Any]] = yaml.safe_load(ACTION.read_text())["runs"]["steps"]
    return steps


def _step(key: str) -> dict[str, Any]:
    for step in _steps():
        if key in (step.get("id"), step.get("name")):
            return step
    raise AssertionError(f"no step {key!r}")


def _run(
    step: dict[str, Any], tmp_path: Path, exprs: dict[str, str]
) -> tuple[subprocess.CompletedProcess[str], Path, Path]:
    def subst(text: str) -> str:
        for expr, value in exprs.items():
            text = text.replace("${{ " + expr + " }}", value)
        assert "${{" not in text, f"unsubstituted expression:\n{text}"
        return text

    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    for name, body in (("nova", _FAKE_NOVA), ("uv", _FAKE_UV)):
        shim = bindir / name
        shim.write_text(body)
        shim.chmod(0o755)
    work = tmp_path / "work"
    work.mkdir(exist_ok=True)
    runner_temp = tmp_path / "runner-temp"
    runner_temp.mkdir(exist_ok=True)
    for name in ("output", "env", "summary"):
        (work / name).write_text("")
    script = tmp_path / "step.sh"
    script.write_text(subst(step["run"]))
    env = {
        "PATH": f"{bindir}{os.pathsep}{os.environ.get('PATH', '/usr/bin:/bin')}",
        "GITHUB_OUTPUT": str(work / "output"),
        "GITHUB_ENV": str(work / "env"),
        "GITHUB_STEP_SUMMARY": str(work / "summary"),
        "RUNNER_TEMP": str(runner_temp),
        "HOME": str(tmp_path),
        "ARGS_LOG": str(tmp_path / "args"),
    }
    for key, value in (step.get("env") or {}).items():
        env[str(key)] = subst(str(value))
    # GitHub runs composite `shell: bash` steps as `bash --noprofile --norc -eo pipefail`.
    proc = subprocess.run(
        ["bash", "--noprofile", "--norc", "-eo", "pipefail", str(script)],
        env=env,
        cwd=work,
        capture_output=True,
        text=True,
        timeout=30,
    )
    return proc, work, tmp_path / "args"


def _assert_not_executed(work: Path) -> None:
    assert not (work / "pwned-subst").exists(), "an input ran as a command substitution"
    assert not (work / "pwned-quote").exists(), "an input closed a quote and ran a command"


# -- static: the whole action ---------------------------------------------------------


def test_no_run_script_pastes_an_input_except_the_command_itself() -> None:
    found: list[tuple[str, str]] = []
    for step in _steps():
        script = step.get("run")
        if not isinstance(script, str):
            continue
        key = str(step.get("id") or step.get("name"))
        for match in _EXPRESSION.finditer(script):
            for name in _INPUT.findall(match.group("body")):
                if (key, name) not in _ALLOWED:
                    found.append((key, name))
    assert found == [], f"run: scripts interpolate inputs; pass them through env: {found}"


def test_the_static_sweep_is_not_vacuous() -> None:
    """The allowlisted `inputs.run` is still found, so the regex matches real text."""
    capture = _step("capture")["run"]
    names = {n for m in _EXPRESSION.finditer(capture) for n in _INPUT.findall(m.group("body"))}
    assert names == {"run"}


# -- behaviour: a hostile value is recorded verbatim and runs nothing ------------------


def test_capture_step_passes_a_hostile_environment_as_one_literal_argument(
    tmp_path: Path,
) -> None:
    proc, work, args = _run(
        _step("capture"),
        tmp_path,
        {"inputs.environment": _PAYLOAD, "inputs.timeout": "", "inputs.run": "true"},
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    _assert_not_executed(work)
    nova_args = args.with_suffix(".nova").read_text().splitlines()
    assert nova_args[nova_args.index("--environment") + 1] == _PAYLOAD
    assert "--timeout" not in nova_args  # empty timeout: nova capture's own default
    assert _PAYLOAD in (work / "summary").read_text()


def test_capture_step_passes_a_set_timeout(tmp_path: Path) -> None:
    proc, work, args = _run(
        _step("capture"),
        tmp_path,
        {"inputs.environment": "test", "inputs.timeout": "300", "inputs.run": "true"},
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    nova_args = args.with_suffix(".nova").read_text().splitlines()
    assert nova_args[nova_args.index("--timeout") + 1] == "300"
    assert nova_args[nova_args.index("--environment") + 1] == "test"


def test_capture_step_hostile_timeout_runs_nothing(tmp_path: Path) -> None:
    proc, work, args = _run(
        _step("capture"),
        tmp_path,
        {"inputs.environment": "test", "inputs.timeout": _PAYLOAD, "inputs.run": "true"},
    )
    _assert_not_executed(work)
    nova_args = args.with_suffix(".nova").read_text().splitlines()
    # Handed over verbatim; `nova capture` itself rejects a non-number (exit 2).
    assert nova_args[nova_args.index("--timeout") + 1] == _PAYLOAD


def test_install_step_builds_the_spec_from_data(tmp_path: Path) -> None:
    proc, work, args = _run(
        _step("Install NovaFabric"),
        tmp_path,
        {"inputs.extras": "all", "inputs.novafabric-version": "0.110.0"},
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert args.with_suffix(".uv").read_text().splitlines()[-1] == "novafabric[all]==0.110.0"


def test_install_step_with_no_extras_or_version_installs_the_core_package(
    tmp_path: Path,
) -> None:
    proc, _, args = _run(
        _step("Install NovaFabric"),
        tmp_path,
        {"inputs.extras": "", "inputs.novafabric-version": ""},
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert args.with_suffix(".uv").read_text().splitlines()[-1] == "novafabric"


def test_install_step_hostile_extras_and_version_run_nothing(tmp_path: Path) -> None:
    proc, work, args = _run(
        _step("Install NovaFabric"),
        tmp_path,
        {"inputs.extras": _PAYLOAD, "inputs.novafabric-version": _PAYLOAD},
    )
    _assert_not_executed(work)
    spec = args.with_suffix(".uv").read_text().splitlines()[-1]
    assert spec == f"novafabric[{_PAYLOAD}]=={_PAYLOAD}"


def test_propagate_step_hostile_artifact_name_runs_nothing(tmp_path: Path) -> None:
    proc, work, _ = _run(
        _step("Propagate the captured command's exit code"),
        tmp_path,
        {
            "steps.capture.outputs.exit-code": "0",
            "steps.validate.outputs.valid": "false",
            "steps.validate.outputs.validate-exit-code": "1",
            "steps.capture.outputs.run-id": "01HRUNID",
            "inputs.artifact-name": _PAYLOAD,
        },
    )
    assert proc.returncode == 1
    _assert_not_executed(work)
    assert _PAYLOAD in proc.stdout
