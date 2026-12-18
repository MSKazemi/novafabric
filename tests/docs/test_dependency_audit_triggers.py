"""When the dependency audits run, and what they report on a pull request (RFC-0002 D1, D2).

``pip-audit (locked deps)`` and ``npm-audit-ok`` are meant to become required checks, so both
must report on every pull request to ``main``. They audit only when the pull request changes a
file the audit depends on (``scripts/audit_scope.py``); otherwise the job succeeds and says why.
Push, scheduled and manual runs always audit.

The dangerous failure is a green check over an audit that did not run. So the decision is
tested against real merge commits, a list of changed files that cannot be computed fails the
job, and every file the audits read must be matched by the path rule.
"""

from __future__ import annotations

import importlib.util
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml
from _public_tree import tracked_paths

from docs._workflow_files import public_workflow_paths

REPO = Path(__file__).resolve().parents[2]
WORKFLOWS = REPO / ".github" / "workflows"
SCRIPT = REPO / "scripts" / "audit_scope.py"
GUARD = "github.repository == 'MSKazemi/novafabric'"

#: workflow file -> (ecosystem of the path rule, id of the job that audits)
AUDITS = {"pip-audit.yml": ("python", "audit"), "npm-audit.yml": ("npm", "audit")}

#: The two check contexts a ruleset can require, and the one job that may report each.
CONTEXTS = {
    "pip-audit (locked deps)": "pip-audit.yml:audit",
    "npm-audit-ok": "npm-audit.yml:npm-audit-ok",
}

#: Every step after the decision runs unless the decision is an explicit "no": a missing
#: output then audits instead of skipping.
UNLESS_NOT_APPLICABLE = "steps.scope.outputs.audit != 'false'"


def _scope() -> ModuleType:
    spec = importlib.util.spec_from_file_location("audit_scope", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _load(name: str) -> dict[Any, Any]:
    doc = yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))
    assert isinstance(doc, dict), name
    return doc


def _on(doc: dict[Any, Any]) -> dict[str, Any]:
    on = doc.get("on", doc.get(True))  # PyYAML reads the bare key `on` as True
    assert isinstance(on, dict), on
    return on


def _steps(workflow: str) -> list[dict[str, Any]]:
    return _load(workflow)["jobs"][AUDITS[workflow][1]]["steps"]


def _words(script: str) -> list[str]:
    return shlex.split(script.replace("\\\n", " "), comments=True)


def _values_after(script: str, flag: str) -> list[str]:
    words = _words(script)
    return [words[i + 1] for i, word in enumerate(words[:-1]) if word == flag]


# ---------------------------------------------------------------------------
# Triggers and check names
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("workflow", sorted(AUDITS))
def test_the_audit_reports_on_every_pull_request_to_main(workflow: str) -> None:
    trigger = _on(_load(workflow))["pull_request"]
    assert trigger == {"branches": ["main"]}, (
        "a path, branch or type filter leaves a required check pending on the pull requests it "
        "excludes; decide inside the job instead (RFC-0002 D2)"
    )


@pytest.mark.parametrize("workflow", sorted(AUDITS))
def test_the_audit_is_scheduled_daily(workflow: str) -> None:
    (entry,) = _on(_load(workflow))["schedule"]
    minute, hour, day_of_month, month, day_of_week = entry["cron"].split()
    assert minute.isdigit() and hour.isdigit(), entry
    assert (day_of_month, month, day_of_week) == ("*", "*", "*"), entry
    assert "workflow_dispatch" in _on(_load(workflow))


def _check_names(job_id: str, job: dict[str, Any]) -> list[str]:
    name = str(job.get("name") or job_id)
    matrix = (job.get("strategy") or {}).get("matrix") or {}
    names = [name]
    for key, values in matrix.items():
        token = "${{ matrix." + str(key) + " }}"
        names = [n.replace(token, str(v)) for n in names for v in values]
    return names


@pytest.mark.parametrize(("context", "owner"), sorted(CONTEXTS.items()))
def test_exactly_one_job_reports_each_audit_context(context: str, owner: str) -> None:
    reporters = [
        f"{path.name}:{job_id}"
        for path in public_workflow_paths(REPO)
        for job_id, job in yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"].items()
        if context in _check_names(job_id, job)
    ]
    assert reporters == [owner]


# ---------------------------------------------------------------------------
# No condition may skip an audit job, and no failure may be masked
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("workflow", sorted(AUDITS))
def test_no_audit_job_can_be_skipped_or_hide_a_failure(workflow: str) -> None:
    for job_id, job in _load(workflow)["jobs"].items():
        condition = " ".join(str(job.get("if", "")).split())
        assert condition in {GUARD, f"always() && {GUARD}"}, f"{job_id}: {condition!r}"
        assert not job.get("continue-on-error"), job_id
        for step in job["steps"]:
            assert not step.get("continue-on-error"), f"{job_id}: {step.get('name')}"


@pytest.mark.parametrize("workflow", sorted(AUDITS))
def test_the_job_decides_first_and_every_later_step_follows_the_decision(workflow: str) -> None:
    checkout, decide, *rest = _steps(workflow)
    assert str(checkout["uses"]).startswith("actions/checkout@")
    assert checkout["with"]["fetch-depth"] == 2, "the merge commit and both of its parents"
    assert decide["id"] == "scope"
    assert "if" not in decide
    assert decide["env"] == {"EVENT_NAME": "${{ github.event_name }}"}
    assert _words(decide["run"]) == [
        "python3",
        "scripts/audit_scope.py",
        "--ecosystem",
        AUDITS[workflow][0],
        "--event",
        "$EVENT_NAME",
    ]
    assert rest, "nothing audits"
    unconditional = [
        str(step.get("name"))
        for step in rest
        if UNLESS_NOT_APPLICABLE not in str(step.get("if", ""))
    ]
    assert unconditional == [], f"add `if: {UNLESS_NOT_APPLICABLE}`: {unconditional}"
    for step in rest:
        condition = str(step["if"]).removeprefix("${{").removesuffix("}}").strip()
        assert condition in {
            UNLESS_NOT_APPLICABLE,
            f"!cancelled() && {UNLESS_NOT_APPLICABLE}",
            f"always() && {UNLESS_NOT_APPLICABLE}",
        }, f"{step.get('name')}: {condition}"


# ---------------------------------------------------------------------------
# npm-audit-ok
# ---------------------------------------------------------------------------


def _npm_ok() -> dict[str, Any]:
    return _load("npm-audit.yml")["jobs"]["npm-audit-ok"]


def test_npm_audit_ok_needs_every_other_job_and_runs_after_a_failure() -> None:
    jobs = set(_load("npm-audit.yml")["jobs"])
    job = _npm_ok()
    assert set(job["needs"]) == jobs - {"npm-audit-ok"}
    assert job["if"] == f"always() && {GUARD}"
    assert "strategy" not in job
    (step,) = job["steps"]
    assert step["env"] == {"RESULT": "${{ needs.audit.result }}"}
    assert "${{" not in step["run"]


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
@pytest.mark.parametrize(
    ("result", "passes"),
    [("success", True), ("failure", False), ("cancelled", False), ("skipped", False), ("", False)],
)
def test_npm_audit_ok_passes_only_when_the_matrix_succeeded(result: str, passes: bool) -> None:
    proc = subprocess.run(
        ["bash", "-e", "-o", "pipefail", "-c", _npm_ok()["steps"][0]["run"]],
        env={"PATH": os.environ["PATH"], "RESULT": result},
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert (proc.returncode == 0) is passes, proc.stdout + proc.stderr


# ---------------------------------------------------------------------------
# The path rule covers what the audits read
# ---------------------------------------------------------------------------


def _tracked(*patterns: str) -> set[str]:
    return {path for pattern in patterns for path in tracked_paths(REPO, pattern)}


def _python_audit_inputs() -> set[str]:
    """What ``pip-audit.yml`` reads, taken from its own commands."""
    inputs: set[str] = set()
    tracked = _tracked("*requirements*.txt")
    for step in _steps("pip-audit.yml")[2:]:
        script = str(step.get("run", ""))
        if "uv export" in script:
            (project,) = _values_after(script, "--project") or ["."]
            inputs |= {str(Path(project) / name) for name in ("uv.lock", "pyproject.toml")}
        inputs |= set(_values_after(script, "-r")) & tracked
        inputs |= set(_values_after(script, "--waivers"))
        inputs |= {word for word in _words(script) if word.startswith("scripts/")}
    return inputs


def _npm_audit_inputs() -> set[str]:
    """What ``npm-audit.yml`` reads: each matrix tree, the gate and its imports, the waivers."""
    trees = _load("npm-audit.yml")["jobs"]["audit"]["strategy"]["matrix"]["tree"]
    inputs = {f"{tree}/{name}" for tree in trees for name in ("package.json", "package-lock.json")}
    for step in _steps("npm-audit.yml")[2:]:
        script = str(step.get("run", ""))
        inputs |= set(_values_after(script, "--waivers"))
        inputs |= {word for word in _words(script) if word.startswith("scripts/")}
    inputs.add("scripts/pip_audit_gate.py")  # npm_audit_gate.py imports its waiver parser
    return inputs


@pytest.mark.parametrize(
    ("workflow", "inputs", "expected"),
    [
        (
            "pip-audit.yml",
            _python_audit_inputs,
            {
                "uv.lock",
                "examples/plugin-hook-reference/uv.lock",
                ".github/tools/mcp-client/requirements.txt",
                ".pip-audit-waivers.toml",
                "scripts/pip_audit_gate.py",
            },
        ),
        (
            "npm-audit.yml",
            _npm_audit_inputs,
            {
                "ui/dashboard/package-lock.json",
                ".npm-audit-waivers.toml",
                "scripts/npm_audit_gate.py",
            },
        ),
    ],
)
def test_the_path_rule_matches_every_file_the_audit_reads(
    workflow: str, inputs: Any, expected: set[str]
) -> None:
    read = inputs()
    assert expected <= read, f"the parser lost an input: {sorted(expected - read)}"  # not vacuous
    ecosystem = AUDITS[workflow][0]
    own = {f".github/workflows/{workflow}", "scripts/audit_scope.py"}
    unmatched = sorted(p for p in read | own if not _scope().affects_audit(ecosystem, p))
    assert unmatched == [], f"a pull request changing these would not be audited: {unmatched}"


@pytest.mark.parametrize(
    ("ecosystem", "patterns"),
    [
        ("python", ("*uv.lock", "*pyproject.toml", "*requirements*.txt", "*requirements*.in")),
        ("npm", ("*package.json", "*package-lock.json", "*npm-shrinkwrap.json", "*.npmrc")),
    ],
)
def test_every_tracked_manifest_and_lockfile_is_matched(
    ecosystem: str, patterns: tuple[str, ...]
) -> None:
    tracked = _tracked(*patterns)
    assert len(tracked) >= 5, tracked
    assert sorted(p for p in tracked if not _scope().affects_audit(ecosystem, p)) == []


@pytest.mark.parametrize(
    ("ecosystem", "path"),
    [
        ("python", "README.md"),
        ("python", "src/novafabric/requirements.py"),
        ("python", "docs/system-requirements.md"),
        ("python", "ui/dashboard/package-lock.json"),
        ("python", ".npm-audit-waivers.toml"),
        ("npm", "uv.lock"),
        ("npm", "ui/dashboard/src/package.ts"),
        ("npm", ".pip-audit-waivers.toml"),
    ],
)
def test_the_path_rule_leaves_other_files_alone(ecosystem: str, path: str) -> None:
    assert not _scope().affects_audit(ecosystem, path)


# ---------------------------------------------------------------------------
# The decision, against real merge commits
# ---------------------------------------------------------------------------


def _git(repo: Path, *args: str) -> None:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        cwd=repo,
        env=env,
        check=True,
        capture_output=True,
        timeout=30,
    )


def _commit(repo: Path, files: dict[str, str | None]) -> None:
    for name, content in files.items():
        path = repo / name
        if content is None:
            path.unlink()
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "--allow-empty", "-m", "c")


def _pull_request(
    tmp_path: Path,
    change: dict[str, str | None],
    *,
    meanwhile_on_main: dict[str, str | None] | None = None,
) -> Path:
    """A checkout shaped like ``refs/pull/N/merge``: base tip first, pull request head second."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _commit(repo, {"README.md": "one\n", "uv.lock": "lock\n" * 20, "web/package.json": "{}\n"})
    _git(repo, "checkout", "-q", "-b", "pr")
    _commit(repo, change)
    _git(repo, "checkout", "-q", "main")
    _commit(repo, meanwhile_on_main or {"other.txt": "main moved\n"})
    _git(repo, "merge", "-q", "--no-ff", "-m", "merge", "pr")
    return repo


def _decide(repo: Path, ecosystem: str, event: str) -> tuple[int, str, str]:
    """Run the script as the workflow does; returns (exit code, GITHUB_OUTPUT, printed text)."""
    output = repo.parent / "github_output"
    output.write_text("", encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GITHUB_OUTPUT=str(output), GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--ecosystem", ecosystem, "--event", event],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    return proc.returncode, output.read_text(encoding="utf-8"), proc.stdout + proc.stderr


@pytest.mark.parametrize(
    ("change", "ecosystem", "audit"),
    [
        ({"README.md": "two\n"}, "python", "false"),
        ({"README.md": "two\n"}, "npm", "false"),
        ({"uv.lock": "changed\n"}, "python", "true"),
        ({"uv.lock": "changed\n"}, "npm", "false"),
        ({"web/package.json": '{"a": 1}\n'}, "npm", "true"),
        ({"web/package.json": '{"a": 1}\n'}, "python", "false"),
        ({"sub/requirements-ci.txt": "x==1\n"}, "python", "true"),
        ({"uv.lock": None}, "python", "true"),
        # A rename must still show the old name, or moving a lockfile away would pass unaudited.
        ({"uv.lock": None, "old-lock.bak": "lock\n" * 20}, "python", "true"),
    ],
)
def test_a_pull_request_is_audited_when_it_changes_a_dependency_file(
    tmp_path: Path, change: dict[str, str | None], ecosystem: str, audit: str
) -> None:
    code, output, printed = _decide(_pull_request(tmp_path, change), ecosystem, "pull_request")
    assert code == 0, printed
    assert output == f"audit={audit}\n", printed
    if audit == "false":
        assert "not audited" in printed
    else:
        assert next(iter(change)) in printed


def test_a_lockfile_changed_on_main_meanwhile_is_not_the_pull_requests_change(
    tmp_path: Path,
) -> None:
    repo = _pull_request(tmp_path, {"README.md": "two\n"}, meanwhile_on_main={"uv.lock": "new\n"})
    code, output, printed = _decide(repo, "python", "pull_request")
    assert (code, output) == (0, "audit=false\n"), printed


def test_a_pull_request_with_no_changed_files_is_audited(tmp_path: Path) -> None:
    code, output, printed = _decide(_pull_request(tmp_path, {}), "python", "pull_request")
    assert (code, output) == (0, "audit=true\n"), printed


@pytest.mark.parametrize("event", ["push", "schedule", "workflow_dispatch", ""])
def test_every_other_event_audits_without_reading_git(tmp_path: Path, event: str) -> None:
    (tmp_path / "plain").mkdir()
    code, output, printed = _decide(tmp_path / "plain", "npm", event)
    assert (code, output) == (0, "audit=true\n"), printed


def test_a_checkout_that_is_not_a_merge_commit_fails(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _commit(repo, {"a": "1\n"})
    _commit(repo, {"a": "2\n"})
    code, output, printed = _decide(repo, "python", "pull_request")
    assert code != 0, printed
    assert output == ""
    assert "cannot list the changed files" in printed


def test_a_shallow_clone_without_the_parents_fails(tmp_path: Path) -> None:
    origin = _pull_request(tmp_path, {"uv.lock": "changed\n"})
    shallow = tmp_path / "shallow"
    _git(tmp_path, "clone", "-q", "--depth", "1", origin.as_uri(), str(shallow))
    code, output, printed = _decide(shallow, "python", "pull_request")
    assert code != 0, printed
    assert output == ""


def test_a_directory_that_is_not_a_repository_fails(tmp_path: Path) -> None:
    (tmp_path / "plain").mkdir()
    code, output, printed = _decide(tmp_path / "plain", "python", "pull_request")
    assert code != 0, printed
    assert output == ""


# ---------------------------------------------------------------------------
# What the documents say
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("rel", ["SECURITY.md", "CONTRIBUTING.md", "docs/ci.md"])
def test_the_document_says_when_the_audits_run(rel: str) -> None:
    text = " ".join((REPO / rel).read_text(encoding="utf-8").split())
    assert "dependency manifest or lockfile" in text, rel
    assert "daily" in text, rel
