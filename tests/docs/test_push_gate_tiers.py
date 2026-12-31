"""The push gate runs the smallest tier that can still see the change — and fails SAFE.

`scripts/test-gate.sh` used to run the whole fast suite (~30 min on a loaded laptop)
for every push, including a one-line Markdown edit. It now asks
`scripts/testsel.py --mode gate` for a tier: none, docs, scoped or full. That makes
the selector a load-bearing correctness boundary, so these guards are mostly about
the escalation paths:

* a path class the gate cannot reason about runs the full suite;
* every non-full tier still runs all of tests/docs;
* a push to main never accepts the import-closure guess (`scoped`), a tag push or a
  push whose refs are unknown always runs everything;
* the stamp is writable inside a git worktree (it used to be a hard-coded
  `.git/...` path, and `.git` is a file there);
* the pre-push hook derives the requirement from git's ref list, and assumes the
  worst when it gets none.
"""

from __future__ import annotations

import importlib.util
import os
import pathlib
import re
import shutil
import subprocess

import pytest

REPO = pathlib.Path(__file__).resolve().parents[2]
SELECTOR = REPO / "scripts" / "testsel.py"
GATE = REPO / "scripts" / "test-gate.sh"
HOOK = REPO / "scripts" / "hooks" / "pre-push-test-gate.sh"


@pytest.fixture(scope="module")
def testsel():
    spec = importlib.util.spec_from_file_location("_testsel_gate", SELECTOR)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# A small synthetic index and source set, so each rule is tested on its own.
INDEX = {
    "tests/docs/test_a.py": [],
    "tests/docs/test_b.py": [],
    "tests/docs/conftest.py": [],
    "tests/cli/test_reads_tour.py": [],
    "tests/cli/test_reads_docs_dir.py": [],
    "tests/cli/test_unrelated.py": ["novafabric.cli"],
    "tests/integration/test_names_tour.py": [],
    "tests/core/test_core.py": ["novafabric.core"],
}
TEXTS = {
    "tests/docs/test_a.py": "",
    "tests/docs/test_b.py": "",
    "tests/docs/conftest.py": "",
    "tests/cli/test_reads_tour.py": 'p = "docs/tutorials/feature-tour.md"',
    "tests/cli/test_reads_docs_dir.py": 'root = REPO / "docs"',
    "tests/cli/test_unrelated.py": "documentation docstring dockets",
    "tests/integration/test_names_tour.py": "feature-tour.md",
    "tests/core/test_core.py": "",
}
# Filler, so the rules above select well under the 40% cap.
for _i in range(30):
    INDEX[f"tests/filler/test_{_i}.py"] = ["novafabric.other"]
    TEXTS[f"tests/filler/test_{_i}.py"] = ""


@pytest.fixture
def selected(testsel):
    def run(paths: list[str], index: dict | None = None, texts: dict | None = None):
        # Every synthetic test file "exists", so the runnable filter keeps it.
        return testsel.select_gate(
            paths, index or INDEX, texts or TEXTS, is_file=lambda _rel: True
        )

    return run


@pytest.mark.parametrize(
    "path",
    [
        "pyproject.toml",
        "uv.lock",
        "Makefile",
        "tests/conftest.py",
        "scripts/test-gate.sh",
        "scripts/testsel.py",
        ".github/workflows/ci.yml",
        "schemas/run-capsule.schema.json",
        ".dualgit/public.allow",
        "src/novafabric/capture/orchestrator.py",
        "src/novafabric/replay/_engine.py",
        "src/novafabric/lineage/_store.py",
        "examples/blackbox_demo/agent.py",
        "tests/fixtures/golden/capsule.json",
        "src/novafabric/schemas/data.json",
        "collector/go.mod",
        "deploy/helm/values.yaml",
        "Dockerfile",
    ],
)
def test_a_path_the_gate_cannot_scope_runs_the_full_suite(selected, path: str) -> None:
    tier, tests, reason = selected([path])
    assert tier == "full", f"{path} selected {tier}: {reason}"
    assert tests == ["*"]


def test_a_full_trigger_wins_even_beside_docs_only_paths(selected) -> None:
    tier, _, _ = selected(["docs/a.md", "README.md", "scripts/test-pool.sh"])
    assert tier == "full"


def test_no_change_runs_nothing(selected) -> None:
    assert selected([])[0] == "none"


def test_a_docs_change_runs_all_of_tests_docs_and_every_test_naming_it(selected) -> None:
    tier, tests, _ = selected(["docs/tutorials/feature-tour.md"])
    assert tier == "docs"
    assert {"tests/docs/test_a.py", "tests/docs/test_b.py"} <= set(tests)
    assert "tests/cli/test_reads_tour.py" in tests, "a test naming the changed path was dropped"
    assert "tests/cli/test_reads_docs_dir.py" in tests, 'a test naming "docs" was dropped'
    assert "tests/cli/test_unrelated.py" not in tests, "'docs' matched inside an unrelated word"


@pytest.mark.parametrize(
    ("source", "named"),
    [
        ('REPO / "docs"', True),
        ("REPO / 'docs'", True),
        ("""mixed = "docs' and 'docs" """, True),
        ('glob("docs/*.md")', True),
        ('p = "docs/tutorials"', True),
        ('p = "elsewhere/feature-tour.md"', True),
        ("documentation docstring dockets", False),
        ('"mydocs" docs', False),
    ],
)
def test_each_way_of_naming_a_changed_path_is_recognised(
    testsel, source: str, named: bool
) -> None:
    texts = {"tests/x/test_one.py": source, "tests/x/test_other.py": "nothing"}
    paths = ["docs/tutorials/feature-tour.md", "README.md"]
    assert testsel._mentioning(paths, texts) == ({"tests/x/test_one.py"} if named else set())


def test_the_index_holds_each_test_files_whole_closure(
    testsel, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two test files that share an import must both get everything it reaches."""
    root = tmp_path.resolve()
    src, tests = root / "src" / "novafabric", root / "tests"
    for rel, body in {
        "a.py": "import novafabric.b\n",
        "b.py": "from novafabric import c\n",
        "c.py": "",
        "d.py": "",
    }.items():
        (src / rel).parent.mkdir(parents=True, exist_ok=True)
        (src / rel).write_text(body, encoding="utf-8")
    tests.mkdir()
    (tests / "test_one.py").write_text("import novafabric.a\n", encoding="utf-8")
    (tests / "test_two.py").write_text(
        "import novafabric.a\nfrom novafabric.d import Symbol\n", encoding="utf-8"
    )
    monkeypatch.setattr(testsel, "REPO", root)
    monkeypatch.setattr(testsel, "SRC", src)
    monkeypatch.setattr(testsel, "TESTS", tests)

    chain = ["novafabric", "novafabric.a", "novafabric.b", "novafabric.c"]
    assert testsel.build_index() == {
        "tests/test_one.py": chain,
        "tests/test_two.py": sorted([*chain, "novafabric.d", "novafabric.d.Symbol"]),
    }


def test_an_import_is_found_in_every_kind_of_block(testsel, tmp_path: pathlib.Path) -> None:
    source = """
import novafabric.a0
def f():
    from novafabric import a1
class C:
    async def g(self):
        with x:
            import novafabric.a2
if x:
    pass
else:
    import novafabric.a3
for _ in x:
    while x:
        import novafabric.a4
    else:
        import novafabric.a5
try:
    import novafabric.a6
except E:
    import novafabric.a7
else:
    import novafabric.a8
finally:
    import novafabric.a9
match x:
    case 1:
        import novafabric.b0
"""
    path = tmp_path / "m.py"
    path.write_text(source, encoding="utf-8")
    found = testsel._imported_modules(path) - {"novafabric"}
    assert found == {f"novafabric.a{i}" for i in range(10)} | {"novafabric.b0"}


def test_the_docs_tier_leaves_out_what_make_test_fast_leaves_out(selected) -> None:
    _, tests, _ = selected(["docs/tutorials/feature-tour.md"])
    assert "tests/integration/test_names_tour.py" not in tests, "tests/integration is CI-only"
    assert not any(t.endswith("conftest.py") for t in tests)


@pytest.mark.parametrize(
    "path",
    ["README.md", "CHANGELOG.md", "ui/dashboard/src/pages/why.astro", "design/adr/0001-x.md"],
)
def test_text_and_front_end_paths_take_the_docs_tier(selected, path: str) -> None:
    tier, tests, _ = selected([path])
    assert tier == "docs"
    assert "tests/docs/test_a.py" in tests


@pytest.mark.parametrize(
    "path", ["design/notes/draft.py", ".claude/plans/x/replay-draft.py", "papers/01/plot.py"]
)
def test_python_in_a_private_notes_tree_is_text_not_scopable_code(selected, path: str) -> None:
    tier, tests, reason = selected([path])
    assert tier == "docs", f"{path}: {reason}"
    assert "tests/docs/test_a.py" in tests


def test_python_outside_src_and_tests_still_runs_the_full_suite(selected) -> None:
    tier, _, _ = selected(["tools/build.py"])
    assert tier == "full"


def test_a_bare_file_name_in_a_notes_tree_does_not_select_unrelated_tests(selected) -> None:
    index = {f"tests/docs/test_{i}.py": [] for i in range(2)}
    index.update({f"tests/x/test_{i}.py": [] for i in range(40)})
    texts = dict.fromkeys(index, "")
    for i in range(40):
        texts[f"tests/x/test_{i}.py"] = 'status = "sha"; name = "capsule.yaml"'
    notes = [".claude/plans/aws-results/run/status", ".claude/plans/aws-results/run/capsule.yaml"]
    tier, tests, reason = selected(notes, index, texts)
    assert tier == "docs", reason
    assert not any(t.startswith("tests/x/") for t in tests)


def test_a_test_that_names_a_notes_path_is_still_selected(selected) -> None:
    index = {"tests/docs/test_a.py": [], "tests/x/test_names_plan.py": []}
    index.update({f"tests/filler/test_{i}.py": [] for i in range(30)})
    texts = dict.fromkeys(index, "")
    texts["tests/x/test_names_plan.py"] = 'p = ".claude/plans/x/y.md"'
    tier, tests, _ = selected([".claude/plans/x/y.md"], index, texts)
    assert tier == "docs" and "tests/x/test_names_plan.py" in tests


def test_python_takes_the_scoped_tier_and_keeps_the_docs_set(selected) -> None:
    tier, tests, _ = selected(["src/novafabric/core.py", "docs/tutorials/feature-tour.md"])
    assert tier == "scoped"
    assert "tests/core/test_core.py" in tests, "the import closure was dropped"
    assert "tests/docs/test_a.py" in tests, "the scoped tier dropped tests/docs"
    assert "tests/cli/test_reads_tour.py" in tests, "Python suppressed the docs selection"


def test_a_selection_over_the_cap_runs_the_full_suite(selected) -> None:
    index = {f"tests/docs/test_{i}.py": [] for i in range(5)}
    index.update({f"tests/x/test_{i}.py": [] for i in range(5)})
    texts = dict.fromkeys(index, "")
    tier, _, reason = selected(["README.md"], index, texts)
    assert tier == "full", f"half the suite selected but tier {tier}: {reason}"


@pytest.mark.parametrize(
    ("tier", "require", "expected"),
    [
        ("docs", "branch", "docs"),
        ("scoped", "branch", "scoped"),
        ("none", "main", "none"),
        ("docs", "main", "docs"),
        ("scoped", "main", "full"),
        ("none", "full", "full"),
        ("docs", "full", "full"),
        ("scoped", "full", "full"),
        ("docs", "bogus", "full"),
    ],
)
def test_the_push_requirement_only_ever_raises_the_tier(
    testsel, tier: str, require: str, expected: str
) -> None:
    got, tests, _ = testsel.apply_requirement(tier, ["tests/docs/test_a.py"], "why", require)
    assert got == expected
    if expected == "full":
        assert tests == ["*"]


def test_gate_mode_prints_a_known_tier_first(testsel) -> None:
    python = REPO / ".venv" / "bin" / "python"
    if not python.exists():  # a fresh worktree: subprocess would raise, not report it
        pytest.skip("no .venv in this tree")
    out = subprocess.run(
        [str(python), str(SELECTOR), "--mode", "gate"],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=False,
        # The selector parses every source and test file of the real tree. Measured
        # 2026-12-25, alone, at load 29-35: 64-81 s of wall clock; 137 s before the selector
        # was made cheaper. Inside a gate it shares the machine with every other test worker, and
        # 180 s was not enough there.
        timeout=600,
    )
    if out.returncode != 0 and "No such file" in out.stderr:
        pytest.skip("no .venv in this tree")
    assert out.returncode == 0, out.stderr
    first = out.stdout.splitlines()[0]
    assert first in testsel.GATE_TIERS, f"unknown tier line {first!r}"


# ── the stamp is writable in a git worktree ─────────────────────────────────────────

_GIT_ENV = {
    "GIT_AUTHOR_NAME": "gate test",
    "GIT_AUTHOR_EMAIL": "gate-test@example.invalid",
    "GIT_COMMITTER_NAME": "gate test",
    "GIT_COMMITTER_EMAIL": "gate-test@example.invalid",
}


def _git(cwd: pathlib.Path, *args: str) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")} | _GIT_ENV
    proc = subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True, check=True, env=env
    )
    return proc.stdout.strip()


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_the_stamp_path_is_writable_inside_a_git_worktree(tmp_path: pathlib.Path) -> None:
    main = tmp_path / "main"
    main.mkdir()
    _git(main, "init", "-q", "--template=", "-b", "main")
    empty_tree = _git(main, "hash-object", "-t", "tree", "--stdin", "-w")
    commit = _git(main, "commit-tree", empty_tree, "-m", "init")
    _git(main, "update-ref", "refs/heads/main", commit)
    worktree = tmp_path / "wt"
    _git(main, "worktree", "add", "-q", "-b", "task", str(worktree), "main")
    assert (worktree / ".git").is_file(), "precondition: .git is a file in a worktree"

    (worktree / "scripts").mkdir()
    shutil.copy2(GATE, worktree / "scripts" / "test-gate.sh")
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    out = subprocess.run(
        ["bash", "scripts/test-gate.sh", "--print-stamp-path"],
        cwd=worktree,
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    assert out.returncode == 0, out.stderr
    stamp = pathlib.Path(out.stdout.strip())
    assert stamp.parent.is_dir(), f"the stamp's directory {stamp.parent} is not a directory"
    stamp.write_text("digest docs\n")  # the old `.git/...` path raised NotADirectoryError
    assert stamp.read_text() == "digest docs\n"


# ── the pre-push hook reads the ref list ────────────────────────────────────────────


@pytest.fixture
def hook_tree(tmp_path: pathlib.Path) -> pathlib.Path:
    """A copy of the hook beside a stub gate that records NOVA_GATE_REQUIRE."""
    (tmp_path / "scripts" / "hooks").mkdir(parents=True)
    shutil.copy2(HOOK, tmp_path / "scripts" / "hooks" / "pre-push-test-gate.sh")
    stub = tmp_path / "scripts" / "test-gate.sh"
    stub.write_text(
        "#!/usr/bin/env bash\n"
        'echo "$NOVA_GATE_REQUIRE" > require.txt\n'
        'echo "${NOVA_GATE_PUBLIC_TAG_PUSH:-unset}" > tag-push.txt\n'
    )
    stub.chmod(0o755)
    return tmp_path


Z = "0" * 40
A = "a" * 40


@pytest.mark.parametrize(
    ("stdin", "expected"),
    [
        (f"refs/heads/task {A} refs/heads/task {Z}\n", "branch"),
        (f"refs/heads/main {A} refs/heads/main {Z}\n", "main"),
        (f"refs/tags/v1 {A} refs/tags/v1 {Z}\n", "full"),
        (f"refs/heads/main {A} refs/heads/main {Z}\nrefs/tags/v1 {A} refs/tags/v1 {Z}\n", "full"),
        (f"(delete) {Z} refs/heads/main {A}\nrefs/heads/t {A} refs/heads/t {Z}\n", "branch"),
        ("", "full"),
    ],
)
def test_the_hook_derives_what_the_push_accepts(
    hook_tree: pathlib.Path, stdin: str, expected: str
) -> None:
    env = {k: v for k, v in os.environ.items() if k != "NOVA_SKIP_TEST_GATE"}
    proc = subprocess.run(
        ["bash", "scripts/hooks/pre-push-test-gate.sh"],
        cwd=hook_tree,
        input=stdin,
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    assert proc.returncode == 0, proc.stderr
    assert (hook_tree / "require.txt").read_text().strip() == expected


def test_every_uv_run_on_the_gate_path_installs_the_extras() -> None:
    """A fresh worktree has no venv: a bare ``uv run`` builds one without the extras.

    The suite imports them (alembic, SQLAlchemy, ...), so the gate would fail on a
    tree that is fine. Covers the gate's fallbacks and the full tier it starts.
    """
    makefile = (REPO / "Makefile").read_text(encoding="utf-8")
    recipe = re.search(r"^test-fast:\n((?:\t.*\n)+)", makefile, re.MULTILINE)
    assert recipe, "no test-fast recipe"
    code = "\n".join(
        line
        for line in GATE.read_text(encoding="utf-8").splitlines()
        if not line.lstrip().startswith("#")
    )
    for name, text in (("scripts/test-gate.sh", code), ("make test-fast", recipe.group(1))):
        runs = re.findall(r"\buv run\b(?: +(\S+))?", text)
        assert runs, f"{name}: no `uv run` found, so this guard checks nothing"
        assert all(flag == "--all-extras" for flag in runs), f"{name}: {runs}"


# ── the stamp and the hook describe what is actually pushed ─────────────────────────


@pytest.fixture
def repo_tree(hook_tree: pathlib.Path) -> pathlib.Path:
    """The hook tree as a git repository with one commit holding one script."""
    shutil.copy2(GATE, hook_tree / "scripts" / "digest-gate.sh")
    (hook_tree / "tool.sh").write_text("echo hi\n")
    (hook_tree / ".gitignore").write_text("require.txt\n")
    _git(hook_tree, "init", "-q", "--template=", "-b", "main")
    _git(hook_tree, "add", "-A")
    _git(hook_tree, "commit", "-q", "-m", "init")
    return hook_tree


def _push(tree: pathlib.Path, sha: str) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.pop("NOVA_SKIP_TEST_GATE", None)
    return subprocess.run(
        ["bash", "scripts/hooks/pre-push-test-gate.sh"],
        cwd=tree,
        input=f"refs/heads/task {sha} refs/heads/task {Z}\n",
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_the_hook_accepts_the_checked_out_commit(repo_tree: pathlib.Path) -> None:
    proc = _push(repo_tree, _git(repo_tree, "rev-parse", "HEAD"))
    assert proc.returncode == 0, proc.stderr
    assert (repo_tree / "require.txt").exists()


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_the_hook_refuses_a_commit_that_is_not_checked_out(repo_tree: pathlib.Path) -> None:
    first = _git(repo_tree, "rev-parse", "HEAD")
    (repo_tree / "tool.sh").write_text("echo changed\n")
    _git(repo_tree, "commit", "-q", "-am", "second")
    proc = _push(repo_tree, first)
    assert proc.returncode != 0
    assert "not the checked-out" in proc.stderr
    assert not (repo_tree / "require.txt").exists(), "the gate must not run on the wrong tree"


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_the_hook_refuses_an_untracked_file_the_tests_would_read(repo_tree: pathlib.Path) -> None:
    (repo_tree / "scripts" / "forgotten.py").write_text("X = 1\n")
    proc = _push(repo_tree, _git(repo_tree, "rev-parse", "HEAD"))
    assert proc.returncode != 0
    assert "untracked" in proc.stderr and "scripts/forgotten.py" in proc.stderr
    assert not (repo_tree / "require.txt").exists()


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_the_hook_ignores_an_untracked_file_outside_the_tested_trees(
    repo_tree: pathlib.Path,
) -> None:
    (repo_tree / "notes.txt").write_text("scratch\n")
    proc = _push(repo_tree, _git(repo_tree, "rev-parse", "HEAD"))
    assert proc.returncode == 0, proc.stderr


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_the_hook_refuses_uncommitted_changes(repo_tree: pathlib.Path) -> None:
    (repo_tree / "tool.sh").write_text("echo not committed\n")
    proc = _push(repo_tree, _git(repo_tree, "rev-parse", "HEAD"))
    assert proc.returncode != 0
    assert "uncommitted" in proc.stderr


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_an_executable_bit_change_changes_the_digest(repo_tree: pathlib.Path) -> None:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}

    def digest() -> str:
        return subprocess.run(
            ["bash", "scripts/digest-gate.sh", "--print-digest"],
            cwd=repo_tree,
            capture_output=True,
            text=True,
            check=True,
            env=env,
            timeout=60,
        ).stdout.strip()

    before = digest()
    assert len(before) == 64
    (repo_tree / "tool.sh").chmod(0o755)
    assert digest() != before


# ── only a public push of tags alone may read the ledger ────────────────────────────

_BRANCH = "refs/heads/task {sha} refs/heads/task {zero}"
_MAIN = "refs/heads/main {sha} refs/heads/main {zero}"
_TAG = "refs/tags/v1 {sha} refs/tags/v1 {zero}"
_TAG2 = "refs/tags/v2 {sha} refs/tags/v2 {zero}"
_DROP_BRANCH = "(delete) {zero} refs/heads/old {sha}"
_DROP_TAG = "(delete) {zero} refs/tags/v0 {sha}"


def _tag_flag(
    cwd: pathlib.Path, lines: tuple[str, ...], left_over: str, git_dir: str | None = None
) -> str:
    """Run the hook for these ref lines and return what it told the gate.

    ``left_over`` is a value already in the shell; pass the opposite of what you expect, so
    the answer can only be the hook's own.
    """
    history = [f"--git-dir={git_dir}", "--work-tree=."] if git_dir else []
    sha = _git(cwd, *history, "rev-parse", "HEAD")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "NOVA_"))}
    env["NOVA_GATE_PUBLIC_TAG_PUSH"] = left_over
    if git_dir:
        env["GIT_DIR"] = git_dir  # as git exports it to a hook
    proc = subprocess.run(
        ["bash", "scripts/hooks/pre-push-test-gate.sh"],
        cwd=cwd,
        input="".join(f"{line.format(sha=sha, zero=Z)}\n" for line in lines),
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    assert proc.returncode == 0, proc.stderr
    return (cwd / "tag-push.txt").read_text().strip()


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
@pytest.mark.parametrize(
    ("lines", "expected"),
    [
        ((_TAG,), "1"),
        ((_TAG, _TAG2), "1"),
        ((_DROP_BRANCH, _TAG), "1"),
        ((_BRANCH,), "0"),
        ((_MAIN,), "0"),
        ((_MAIN, _TAG), "0"),
        ((_TAG, _BRANCH), "0"),
        ((_DROP_TAG,), "0"),
        ((), "0"),
    ],
)
def test_the_hook_allows_the_ledger_only_for_tags_alone(
    repo_tree: pathlib.Path, lines: tuple[str, ...], expected: str
) -> None:
    assert _tag_flag(repo_tree, lines, left_over="0" if expected == "1" else "1") == expected


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_a_tag_push_from_a_public_worktree_may_read_the_ledger(
    repo_tree: pathlib.Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    worktree = tmp_path_factory.mktemp("tags") / "wt"
    _git(repo_tree, "worktree", "add", "-q", "--detach", str(worktree), "main")
    assert _tag_flag(worktree, (_TAG,), left_over="0") == "1"


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_a_tag_push_of_the_private_history_never_reads_the_ledger_this_way(
    repo_tree: pathlib.Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    private = ("--git-dir=.git-private", "--work-tree=.")
    _git(repo_tree, *private, "init", "-q", "--template=", "-b", "main")
    _git(repo_tree, *private, "add", "scripts", "tool.sh")
    _git(repo_tree, *private, "commit", "-q", "-m", "private")
    assert _tag_flag(repo_tree, (_TAG,), left_over="1", git_dir=".git-private") == "0"

    worktree = tmp_path_factory.mktemp("private") / "wt"
    add = ("worktree", "add", "-q", "--detach", str(worktree), "main")
    _git(repo_tree, "--git-dir=.git-private", *add)
    assert _tag_flag(worktree, (_TAG,), left_over="1") == "0"
