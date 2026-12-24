"""``scripts/check_api_contract.py``: the dashboard API contract version moves with the API.

Each case builds a throwaway git repository with ``api/openapi-dashboard.yaml`` committed
and tagged as a release, changes the working-tree copy, and runs the guard against that
tag the way the CI ``lint`` job does (#263). Commits are made with plumbing
(``write-tree`` / ``commit-tree``) so no hook from the machine's git template runs.
"""

from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO = Path(__file__).resolve().parents[1]

_spec = importlib.util.spec_from_file_location(
    "check_api_contract", REPO / "scripts" / "check_api_contract.py"
)
assert _spec and _spec.loader
guard = importlib.util.module_from_spec(_spec)
sys.modules["check_api_contract"] = guard
_spec.loader.exec_module(guard)

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="needs git")

_GIT_ENV = {
    "GIT_AUTHOR_NAME": "contract test",
    "GIT_AUTHOR_EMAIL": "contract-test@example.invalid",
    "GIT_COMMITTER_NAME": "contract test",
    "GIT_COMMITTER_EMAIL": "contract-test@example.invalid",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": os.devnull,
}

_BASE_OPS: dict[str, list[str]] = {
    "GET /api/runs": ["run_id", "status"],
    "GET /api/holds": ["hold_id"],
}
_BASE_CAPS = {"runs": "GET /api/runs", "holds": "GET /api/holds"}


@pytest.fixture(autouse=True)
def _isolated_git(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """No GIT_DIR/GIT_INDEX_FILE from a calling hook, no user or system git config."""
    for key in list(os.environ):
        if key.startswith("GIT_"):
            monkeypatch.delenv(key)
    for key, value in _GIT_ENV.items():
        monkeypatch.setenv(key, value)
    yield


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True)
    return proc.stdout.strip()


def _spec_doc(
    contract: str | None,
    ops: dict[str, list[str]] | None = None,
    caps: dict[str, str] | None = None,
    websockets: list[str] | None = None,
) -> dict[str, Any]:
    """A minimal generated-looking document: one ``$ref`` response model per operation."""
    ops = _BASE_OPS if ops is None else ops
    caps = _BASE_CAPS if caps is None else caps
    paths: dict[str, Any] = {}
    schemas: dict[str, Any] = {}
    for i, (op, fields) in enumerate(sorted(ops.items())):
        method, path = op.split(" ", 1)
        model = f"Model{i}"
        schemas[model] = {
            "type": "object",
            "properties": {f: {"type": "string"} for f in fields},
        }
        paths.setdefault(path, {})[method.lower()] = {
            "operationId": f"dashboard{i}",
            "responses": {
                "200": {
                    "description": "ok",
                    "content": {
                        "application/json": {"schema": {"$ref": f"#/components/schemas/{model}"}}
                    },
                }
            },
        }
    info: dict[str, Any] = {"title": "t", "version": "0.0.0", "x-nova-capabilities": caps}
    if contract is not None:
        info["x-nova-api-contract"] = contract
    return {
        "openapi": "3.1.0",
        "info": info,
        "paths": paths,
        "components": {"schemas": schemas},
        "x-nova-websockets": websockets or [],
    }


def _write(repo: Path, doc: dict[str, Any] | None) -> None:
    target = repo / "api" / "openapi-dashboard.yaml"
    if doc is None:
        target.unlink(missing_ok=True)
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(yaml.safe_dump(doc, sort_keys=True))


def _commit(repo: Path, message: str) -> str:
    _git(repo, "add", "-A")
    tree = _git(repo, "write-tree")
    parent = subprocess.run(
        ["git", "rev-parse", "--verify", "--quiet", "HEAD"],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    ).stdout.strip()
    args = ["commit-tree", tree, "-m", message] + (["-p", parent] if parent else [])
    sha = _git(repo, *args)
    _git(repo, "update-ref", "refs/heads/main", sha)
    return sha


def _release(tmp_path: Path, baseline: dict[str, Any] | None, tag: str = "v1.0.0") -> Path:
    """A repo whose tag *tag* carries *baseline* (``None``: no spec file at the tag)."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "--template=", "-b", "main")
    (repo / "README").write_text("x\n")
    _write(repo, baseline)
    _commit(repo, "release")
    _git(repo, "tag", tag)
    return repo


def _check(
    repo: Path, capsys: pytest.CaptureFixture[str], *, commit: bool = True
) -> tuple[int, str]:
    """Run the guard as CI does on a commit after the release (``commit=False``: as is).

    The working tree is committed first, so HEAD is not the tagged release commit, whose
    own tags the guard excludes from the baseline.
    """
    if commit:
        _commit(repo, "change after the release")
    code = guard.main(["--repo", str(repo)])
    out = capsys.readouterr()
    return code, out.out + out.err


# ── no baseline: the first release sets it ──────────────────────────────────────


def test_tag_without_the_spec_file_passes_with_a_notice(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _release(tmp_path, None)
    _write(repo, _spec_doc("1.0"))
    code, out = _check(repo, capsys)
    assert code == 0
    assert "first release sets the baseline" in out
    assert "v1.0.0 has no api/openapi-dashboard.yaml" in out


def test_tag_without_a_contract_version_passes_with_a_notice(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _release(tmp_path, _spec_doc(None))
    _write(repo, _spec_doc("1.0", ops={"GET /api/runs": ["run_id"]}))  # a removal, unbumped
    code, out = _check(repo, capsys)
    assert code == 0
    assert "first release sets the baseline" in out


def test_no_release_tag_passes_with_a_notice(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "--template=", "-b", "main")
    _write(repo, _spec_doc("1.0"))
    _commit(repo, "untagged")
    code, out = _check(repo, capsys)
    assert code == 0
    assert "no earlier v* release tag" in out


# ── removals need a MAJOR bump ───────────────────────────────────────────────────


_REMOVALS = {
    "operation": (_spec_doc("1.0", ops={"GET /api/runs": ["run_id", "status"]}), "GET /api/holds"),
    "response field": (
        _spec_doc("1.0", ops={"GET /api/runs": ["run_id"], "GET /api/holds": ["hold_id"]}),
        "GET /api/runs 200: status",
    ),
    "capability": (_spec_doc("1.0", caps={"runs": "GET /api/runs"}), "capability holds"),
}


@pytest.mark.parametrize("kind", sorted(_REMOVALS))
def test_removal_without_a_major_bump_fails(
    kind: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _release(tmp_path, _spec_doc("1.0"))
    doc, named = _REMOVALS[kind]
    _write(repo, doc)
    code, out = _check(repo, capsys)
    assert code == 1
    assert "needs a MAJOR bump (1.0 -> 2.0)" in out
    assert named in out
    assert "API_CONTRACT_VERSION" in out and "DASHBOARD_API_CONTRACT" in out


def test_removal_with_only_a_minor_bump_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _release(tmp_path, _spec_doc("1.0"))
    _write(repo, _spec_doc("1.1", ops={"GET /api/runs": ["run_id", "status"]}))
    code, out = _check(repo, capsys)
    assert code == 1
    assert "MAJOR bump" in out


def test_removal_with_a_major_bump_passes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _release(tmp_path, _spec_doc("1.3"))
    _write(repo, _spec_doc("2.0", ops={"GET /api/runs": ["run_id", "status"]}))
    code, out = _check(repo, capsys)
    assert code == 0, out
    assert "covered by the MAJOR bump to 2.0" in out


def test_changed_capability_route_needs_a_major_bump(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _release(tmp_path, _spec_doc("1.0"))
    moved = {"runs": "GET /api/runs", "holds": "GET /api/runs"}
    _write(repo, _spec_doc("1.1", caps=moved))
    code, out = _check(repo, capsys)
    assert code == 1
    assert "capability holds: GET /api/holds -> GET /api/runs" in out


# ── additions need a MINOR (or MAJOR) bump ───────────────────────────────────────


_ADDITIONS = {
    "operation": _spec_doc("1.0", ops={**_BASE_OPS, "GET /api/new": ["x"]}),
    "response field": _spec_doc(
        "1.0", ops={"GET /api/runs": ["run_id", "status", "cost"], "GET /api/holds": ["hold_id"]}
    ),
    "capability": _spec_doc("1.0", caps={**_BASE_CAPS, "new": "GET /api/holds"}),
    "websocket": _spec_doc("1.0", websockets=["/ws/new"]),
}


@pytest.mark.parametrize("kind", sorted(_ADDITIONS))
def test_addition_without_a_bump_fails(
    kind: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _release(tmp_path, _spec_doc("1.0"))
    _write(repo, _ADDITIONS[kind])
    code, out = _check(repo, capsys)
    assert code == 1
    assert "needs at least a MINOR bump (1.0 -> 1.1)" in out


@pytest.mark.parametrize("bumped", ["1.1", "2.0"])
def test_addition_with_a_bump_passes(
    bumped: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _release(tmp_path, _spec_doc("1.0"))
    _write(repo, _spec_doc(bumped, ops={**_BASE_OPS, "GET /api/new": ["x"]}))
    code, out = _check(repo, capsys)
    assert code == 0, out
    assert "operation GET /api/new" in out


def test_fields_of_a_new_operation_are_not_listed_one_by_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _release(tmp_path, _spec_doc("1.0"))
    _write(repo, _spec_doc("1.0", ops={**_BASE_OPS, "GET /api/new": ["a", "b"]}))
    code, out = _check(repo, capsys)
    assert code == 1
    assert "operation GET /api/new" in out
    assert "GET /api/new 200: a" not in out


# ── other verdicts ───────────────────────────────────────────────────────────────


def test_unchanged_contract_passes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    repo = _release(tmp_path, _spec_doc("1.0"))
    code, out = _check(repo, capsys)
    assert code == 0
    assert "No operation, response field or capability changed" in out


def test_version_going_backwards_fails(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    repo = _release(tmp_path, _spec_doc("1.2"))
    _write(repo, _spec_doc("1.1"))
    code, out = _check(repo, capsys)
    assert code == 1
    assert "went backwards" in out


def test_baseline_is_the_latest_reachable_release_tag(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _release(tmp_path, _spec_doc("1.0"), tag="v1.0.0")
    _write(repo, _spec_doc("1.1", ops={**_BASE_OPS, "GET /api/new": ["x"]}))
    _commit(repo, "next release")
    _git(repo, "tag", "v1.1.0")
    code, out = _check(repo, capsys)  # a commit after v1.1.0: against it, nothing changed
    assert code == 0, out
    assert "v1.1.0 1.1" in out


def test_a_branch_without_the_latest_release_is_compared_with_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # v1.1.0 was released on a commit this branch does not contain: against the reachable
    # v1.0.0 nothing changed, but the branch lacks an operation v1.1.0 published.
    repo = _release(tmp_path, _spec_doc("1.0"), tag="v1.0.0")
    fork = _git(repo, "rev-parse", "HEAD")
    _write(repo, _spec_doc("1.1", ops={**_BASE_OPS, "GET /api/new": ["x"]}))
    _commit(repo, "release 1.1")
    _git(repo, "tag", "v1.1.0")
    _git(repo, "update-ref", "refs/heads/main", fork)
    _write(repo, _spec_doc("1.0"))
    (repo / "README").write_text("branch\n")
    code, out = _check(repo, capsys)
    assert code == 1, out
    assert "v1.1.0 1.1" in out and "went backwards" in out


def test_an_older_commit_is_not_compared_with_the_release_that_contains_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _release(tmp_path, _spec_doc("1.0"), tag="v1.0.0")
    (repo / "README").write_text("older\n")
    older = _commit(repo, "between releases")
    _write(repo, _spec_doc("1.1", ops={**_BASE_OPS, "GET /api/new": ["x"]}))
    _commit(repo, "release 1.1")
    _git(repo, "tag", "v1.1.0")
    _git(repo, "reset", "-q", "--hard", older)
    code, out = _check(repo, capsys, commit=False)  # a re-run of CI on the older commit
    assert code == 0, out
    assert "v1.1.0" not in out


def test_a_tagged_head_is_compared_with_the_previous_release_not_itself(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # The tag run of a release: HEAD carries v1.1.0, and it removed an operation without a
    # MAJOR bump. Comparing v1.1.0 with itself would pass; v1.0.0 is the baseline.
    repo = _release(tmp_path, _spec_doc("1.0"), tag="v1.0.0")
    _write(repo, _spec_doc("1.1", ops={"GET /api/runs": ["run_id", "status"]}))
    _commit(repo, "release 1.1")
    _git(repo, "tag", "v1.1.0")
    _git(repo, "tag", "also-on-head")
    code, out = _check(repo, capsys, commit=False)
    assert code == 1, out
    assert "v1.0.0 1.0" in out
    assert "operation GET /api/holds" in out and "MAJOR bump" in out


def test_a_pre_release_tag_is_never_the_baseline(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # v2.0.0-rc1 already carries the unbumped addition; against it nothing changed. The
    # baseline must be v1.0.0, against which the addition needs a MINOR bump.
    repo = _release(tmp_path, _spec_doc("1.0"), tag="v1.0.0")
    _write(repo, _spec_doc("1.0", ops={**_BASE_OPS, "GET /api/new": ["x"]}))
    _commit(repo, "candidate")
    _git(repo, "tag", "v2.0.0-rc1")
    (repo / "README").write_text("after the candidate\n")
    _commit(repo, "after the candidate")
    code, out = _check(repo, capsys)
    assert code == 1, out
    assert "v1.0.0 1.0" in out
    assert "v2.0.0-rc1" not in out


def test_error_responses_are_not_contract_fields(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    validation_error = {
        "type": "object",
        "properties": {
            "detail": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {"loc": {"type": "array"}, "msg": {"type": "string"}},
                },
            }
        },
    }
    base = _spec_doc("1.0")
    base["components"]["schemas"]["HTTPValidationError"] = validation_error
    base["paths"]["/api/runs"]["get"]["responses"]["422"] = {
        "description": "Validation Error",
        "content": {
            "application/json": {"schema": {"$ref": "#/components/schemas/HTTPValidationError"}}
        },
    }
    repo = _release(tmp_path, base)
    _write(repo, _spec_doc("1.0"))  # the 422 response went away with the last parameter
    code, out = _check(repo, capsys)
    assert code == 0, out
    assert "No operation, response field or capability changed" in out
    fields = guard.surface(base).fields
    assert fields and all(" 200: " in f for f in fields)


def test_head_without_a_contract_version_cannot_be_checked(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _release(tmp_path, _spec_doc("1.0"))
    _write(repo, _spec_doc(None))
    code, out = _check(repo, capsys)
    assert code == 2
    assert "x-nova-api-contract" in out


def test_shallow_clone_cannot_be_checked(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    origin = _release(tmp_path, _spec_doc("1.0"))
    _write(origin, _spec_doc("1.0", ops={**_BASE_OPS, "GET /api/new": ["x"]}))
    _commit(origin, "after the release")
    clone = tmp_path / "clone"
    _git(tmp_path, "clone", "-q", "--template=", "--depth", "1", origin.as_uri(), str(clone))
    code, out = _check(clone, capsys, commit=False)
    assert code == 2
    assert "shallow clone" in out and "fetch-depth: 0" in out


def test_unknown_baseline_cannot_be_checked(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _release(tmp_path, _spec_doc("1.0"))
    code = guard.main(["--repo", str(repo), "--baseline", "no-such-ref"])
    assert code == 2
    assert "not a commit" in capsys.readouterr().err


# ── schema walking ───────────────────────────────────────────────────────────────


def test_field_paths_follow_refs_arrays_and_stop_on_cycles() -> None:
    doc: dict[str, Any] = {
        "components": {
            "schemas": {
                "Node": {
                    "type": "object",
                    "properties": {
                        "name": {"type": "string"},
                        "children": {
                            "type": "array",
                            "items": {"$ref": "#/components/schemas/Node"},
                        },
                        "meta": {
                            "anyOf": [{"$ref": "#/components/schemas/Meta"}, {"type": "null"}]
                        },
                    },
                },
                "Meta": {"type": "object", "properties": {"k": {"type": "string"}}},
            }
        }
    }
    paths = set(guard._field_paths(doc, {"$ref": "#/components/schemas/Node"}, "", frozenset(), 0))
    assert paths == {"name", "children", "meta", "meta.k"}


def test_the_generated_document_has_a_parseable_contract_version() -> None:
    doc = yaml.safe_load((REPO / "api" / "openapi-dashboard.yaml").read_text(encoding="utf-8"))
    version = guard.ContractVersion.parse(guard.contract_version(doc), where="HEAD")
    assert version.major >= 1
    assert guard.surface(doc).capabilities, "x-nova-capabilities is empty"


def test_ci_lint_job_runs_the_guard_with_full_history() -> None:
    ci = yaml.safe_load((REPO / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    steps = ci["jobs"]["lint"]["steps"]
    checkout = next(s for s in steps if str(s.get("uses", "")).startswith("actions/checkout@"))
    assert checkout["with"]["fetch-depth"] == 0, "git describe needs history and tags"
    assert any("scripts/check_api_contract.py" in str(s.get("run", "")) for s in steps)


def test_help_works_when_docstrings_are_stripped() -> None:
    """``python -OO`` sets ``__doc__`` to ``None``; ``--help`` must not depend on it."""
    proc = subprocess.run(
        [sys.executable, "-OO", str(REPO / "scripts" / "check_api_contract.py"), "--help"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "contract version must move" in proc.stdout
