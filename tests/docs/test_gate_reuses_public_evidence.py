"""A private push must not rerun the product suite on public files that already passed.

This folder carries two gits: ``.git`` (the public repository) and ``.git-private``
(a superset that adds private files). ``scripts/test-gate.sh`` keys its stamp on a
digest of the files the pushing git lists, so a private worktree, which lists the
private files too, never matched the public digest: every private push of
byte-identical public files ran the whole fast suite again.

The gate now also digests a private worktree's PUBLIC files alone, with the public
git's own ignore rules, and reuses a full pass recorded for that digest. These tests
build a small dual-git tree and pin the three properties that make the shortcut safe:

* identical public files give the public tree's own digest;
* one changed public byte, or a changed executable bit, gives a different digest;
* private-only files never change it, and they alone are still selected for tests.
"""

from __future__ import annotations

import importlib.util
import os
import pathlib
import shutil
import subprocess

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
GATE = REPO_ROOT / "scripts" / "test-gate.sh"
SELECTOR = REPO_ROOT / "scripts" / "testsel.py"

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="needs git")

_GIT_ENV = {
    "GIT_AUTHOR_NAME": "gate test",
    "GIT_AUTHOR_EMAIL": "gate-test@example.invalid",
    "GIT_COMMITTER_NAME": "gate test",
    "GIT_COMMITTER_EMAIL": "gate-test@example.invalid",
}


def _env() -> dict[str, str]:
    # these tests run inside the push hook too, which exports GIT_* and NOVA_GATE_*: drop both
    return {
        k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "NOVA_GATE_"))
    } | _GIT_ENV


def _git(cwd: pathlib.Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True, check=True, env=_env()
    )
    return proc.stdout.strip()


def _gate(cwd: pathlib.Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(cwd / "scripts" / "test-gate.sh"), *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
        env=_env(),
    )


@pytest.fixture
def dual(tmp_path: pathlib.Path) -> dict[str, pathlib.Path]:
    """A public tree with a firewall, a private superset gitdir, and a private worktree."""
    root = tmp_path / "root"
    (root / "scripts").mkdir(parents=True)
    shutil.copy2(GATE, root / "scripts" / "test-gate.sh")
    (root / "pub.txt").write_text("public\n")
    (root / "notes").mkdir()
    (root / "notes" / "private.md").write_text("private\n")

    _git(root, "init", "-q", "--template=", "-b", "main")
    # The public firewall: ignore everything, re-include the public surface.
    (root / ".git" / "info").mkdir(exist_ok=True)
    (root / ".git" / "info" / "exclude").write_text("/*\n!/scripts/\n!/pub.txt\n")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "public")

    priv = ["--git-dir=.git-private", "--work-tree=."]
    _git(root, *priv, "init", "-q", "--template=", "-b", "main")
    _git(root, *priv, "add", "pub.txt", "scripts", "notes")
    _git(root, *priv, "commit", "-q", "-m", "private superset")
    wt = tmp_path / "private-wt"
    _git(root, "--git-dir=.git-private", "worktree", "add", "-q", "--detach", str(wt), "main")
    return {"root": root, "wt": wt}


def _public_digest(dual: dict[str, pathlib.Path]) -> str:
    proc = _gate(dual["wt"], "--print-public-digest")
    assert proc.returncode == 0, proc.stderr
    return proc.stdout.strip()


def _digest(path: pathlib.Path) -> str:
    proc = _gate(path, "--print-digest")
    assert proc.returncode == 0, proc.stderr
    return proc.stdout.strip()


def test_identical_public_files_give_the_public_trees_own_digest(dual) -> None:
    assert len(_public_digest(dual)) == 64
    assert _public_digest(dual) == _digest(dual["root"])


def test_a_private_only_file_does_not_change_the_public_digest(dual) -> None:
    before = _public_digest(dual)
    (dual["wt"] / "notes" / "another.md").write_text("more private notes\n")
    (dual["wt"] / "notes" / "private.md").write_text("edited\n")
    assert _public_digest(dual) == before


def test_one_changed_public_byte_changes_the_public_digest(dual) -> None:
    before = _public_digest(dual)
    (dual["wt"] / "pub.txt").write_text("public!\n")
    assert _public_digest(dual) != before


def test_a_new_public_file_changes_the_public_digest(dual) -> None:
    before = _public_digest(dual)
    (dual["wt"] / "scripts" / "new.sh").write_text("#!/bin/sh\n")
    assert _public_digest(dual) != before


def test_a_changed_executable_bit_changes_the_public_digest(dual) -> None:
    before = _public_digest(dual)
    target = dual["wt"] / "pub.txt"
    target.chmod(target.stat().st_mode | 0o111)
    assert _public_digest(dual) != before


def test_the_public_digest_is_refused_outside_a_private_worktree(dual) -> None:
    assert _gate(dual["root"], "--print-public-digest").returncode == 2


def test_the_ledger_lives_in_the_public_gitdir_and_accepts_only_full_passes(dual) -> None:
    ledger = pathlib.Path(_gate(dual["wt"], "--print-ledger-path").stdout.strip())
    assert ledger == dual["root"] / ".git" / "nova-gate-evidence"
    digest = _public_digest(dual)

    assert _gate(dual["wt"], "--ledger-has-full", digest).returncode == 1  # no ledger yet
    ledger.write_text(f"{digest} docs - 2026-12-22T00:00:00Z\n")
    assert _gate(dual["wt"], "--ledger-has-full", digest).returncode == 1  # docs is not full
    ledger.write_text(f"{'0' * 64} full - 2026-12-22T00:00:00Z\n")
    assert _gate(dual["wt"], "--ledger-has-full", digest).returncode == 1  # another tree
    ledger.write_text(f"{digest} full abc 2026-12-22T00:00:00Z\n")
    assert _gate(dual["wt"], "--ledger-has-full", digest).returncode == 0
    # The public side reads the same ledger.
    assert _gate(dual["root"], "--ledger-has-full", digest).returncode == 0


@pytest.fixture
def testsel():
    spec = importlib.util.spec_from_file_location("_testsel_evidence", SELECTOR)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_only_private_only_paths_are_left_for_testing(dual, testsel, monkeypatch) -> None:
    monkeypatch.setattr(testsel, "REPO", dual["wt"])
    paths = ["pub.txt", "scripts/test-gate.sh", "notes/private.md", "notes/gone.md"]
    left = testsel.private_only_paths(paths, str(dual["root"] / ".git"))
    assert left == ["notes/private.md", "notes/gone.md"]


def test_an_unreadable_public_gitdir_keeps_every_path(dual, testsel, monkeypatch) -> None:
    monkeypatch.setattr(testsel, "REPO", dual["wt"])
    assert testsel.private_only_paths(["pub.txt"], str(dual["root"] / "missing")) is None


def _gate_push(cwd: pathlib.Path, require: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(cwd / "scripts" / "test-gate.sh")],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
        env=_env() | {"NOVA_GATE_REQUIRE": require},
    )


def test_a_private_tag_push_reuses_a_full_pass_and_runs_nothing(dual) -> None:
    ledger = dual["root"] / ".git" / "nova-gate-evidence"
    ledger.write_text(f"{_public_digest(dual)} full abc 2026-12-22T00:00:00Z\n")
    result = _gate_push(dual["wt"], "full")
    assert result.returncode == 0, result.stderr
    assert "the full suite is satisfied" in result.stderr


def test_without_a_recorded_pass_a_private_tag_push_gets_no_shortcut(dual) -> None:
    result = _gate_push(dual["wt"], "full")
    assert "the full suite is satisfied" not in result.stderr
    assert (
        "running make test-fast" in result.stderr
    )  # the normal full gate (it fails here: no Makefile)


def test_the_public_side_never_takes_the_private_shortcut(dual) -> None:
    ledger = dual["root"] / ".git" / "nova-gate-evidence"
    ledger.write_text(f"{_digest(dual['root'])} full abc 2026-12-22T00:00:00Z\n")
    result = _gate_push(dual["root"], "full")
    assert "the full suite is satisfied" not in result.stderr


def test_a_push_without_evidence_refuses_an_unasked_laptop_full_run(dual) -> None:
    env = _env() | {"NOVA_GATE_REQUIRE": "full", "NOVA_GATE_FROM_PUSH": "1"}
    gate = str(dual["wt"] / "scripts" / "test-gate.sh")
    refused = subprocess.run(
        ["bash", gate], cwd=dual["wt"], capture_output=True, text=True, check=False, env=env
    )
    assert refused.returncode == 1
    assert "Run the AWS check" in refused.stderr
    assert "running make test-fast" not in refused.stderr
    asked = subprocess.run(
        ["bash", gate],
        cwd=dual["wt"],
        capture_output=True,
        text=True,
        check=False,
        env=env | {"NOVA_GATE_LAPTOP_FULL": "1"},
    )
    assert "running make test-fast" in asked.stderr


# --- A public tag push reads the ledger, not only the worktree's last stamp ---

_TAG_MESSAGE = "the tag push is satisfied"


def _gate_tag(
    cwd: pathlib.Path, require: str = "full", flag: str | None = "1", **extra: str
) -> subprocess.CompletedProcess[str]:
    """The gate as the hook runs it for a public push of tags alone (``flag="1"``)."""
    env = _env() | {"NOVA_GATE_REQUIRE": require, "NOVA_GATE_FROM_PUSH": "1"} | extra
    if flag is not None:
        env["NOVA_GATE_PUBLIC_TAG_PUSH"] = flag
    return subprocess.run(
        ["bash", str(cwd / "scripts" / "test-gate.sh")],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )


def _record(dual: dict[str, pathlib.Path], tier: str = "full", digest: str | None = None) -> None:
    ledger = dual["root"] / ".git" / "nova-gate-evidence"
    ledger.write_text(f"{digest or _digest(dual['root'])} {tier} abc 2026-12-31T00:00:00Z\n")


def _assert_judged_normally(result: subprocess.CompletedProcess[str]) -> None:
    assert result.returncode == 1, result.stderr
    assert "no recorded full pass matches" in result.stderr
    assert _TAG_MESSAGE not in result.stderr


def test_a_public_tag_push_reuses_a_recorded_pass_after_another_run_took_the_stamp(dual) -> None:
    _record(dual)
    (dual["root"] / ".git" / "nova-test-gate-passed").write_text(f"{'0' * 64} full\n")
    result = _gate_tag(dual["root"])
    assert result.returncode == 0, result.stderr
    assert _TAG_MESSAGE in result.stderr
    assert "running make test-fast" not in result.stderr


def test_a_public_tag_push_without_a_ledger_is_judged_normally(dual) -> None:
    _assert_judged_normally(_gate_tag(dual["root"]))


@pytest.mark.parametrize("tier", ["none", "docs", "scoped"])
def test_a_public_tag_push_accepts_no_lower_tier(dual, tier: str) -> None:
    _record(dual, tier=tier)
    _assert_judged_normally(_gate_tag(dual["root"]))


def test_a_public_tag_push_ignores_a_pass_for_other_files(dual) -> None:
    _record(dual, digest="0" * 64)
    _assert_judged_normally(_gate_tag(dual["root"]))


@pytest.mark.parametrize("change", ["byte", "new file", "executable bit"])
def test_a_public_tag_push_after_a_change_is_judged_normally(dual, change: str) -> None:
    _record(dual)
    target = dual["root"] / "pub.txt"
    if change == "byte":
        target.write_text("public!\n")
    elif change == "new file":
        (dual["root"] / "scripts" / "new.sh").write_text("#!/bin/sh\n")
    else:
        target.chmod(target.stat().st_mode | 0o111)
    _assert_judged_normally(_gate_tag(dual["root"]))


@pytest.mark.parametrize("flag", [None, "0", "", "yes"])
def test_the_ledger_is_used_only_when_the_hook_says_tags_alone(dual, flag: str | None) -> None:
    _record(dual)
    _assert_judged_normally(_gate_tag(dual["root"], flag=flag))


@pytest.mark.parametrize("require", ["branch", "main"])
def test_a_branch_or_main_push_never_takes_the_tag_path(dual, require: str) -> None:
    # This tree has no selector, so both fall to the full tier and must be refused.
    _record(dual)
    _assert_judged_normally(_gate_tag(dual["root"], require=require))


def test_the_tag_flag_does_not_reach_the_suite(dual) -> None:
    (dual["root"] / "Makefile").write_text("test-fast:\n\t@env > seen.env\n")
    _gate_tag(dual["root"], NOVA_GATE_LAPTOP_FULL="1")
    seen = (dual["root"] / "seen.env").read_text()
    assert "NOVA_GATE_PUBLIC_TAG_PUSH" not in seen


def test_the_push_hook_marks_its_gate_run() -> None:
    hook = (REPO_ROOT / "scripts" / "hooks" / "pre-push-test-gate.sh").read_text()
    assert "export NOVA_GATE_FROM_PUSH=1" in hook
