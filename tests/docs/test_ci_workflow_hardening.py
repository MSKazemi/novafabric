"""Every CI workflow keeps the workflow security baseline (#217).

``docs/ci.md`` ("Workflow security baseline") lists the rules and records the CI audit for
issue #217. This guard keeps them true for every file in ``.github/workflows/``, so a new
workflow is checked from its first commit rather than after someone adds it to a list.

Rules for **every** workflow:

1. every job that runs on a runner has a positive integer ``timeout-minutes`` no larger
   than :data:`MAX_TIMEOUT_MINUTES` (a reusable-workflow call has no runner and is exempt);
2. every ``uses:`` of a third-party action names a full 40-hex commit SHA and carries a
   ``# vX.Y.Z`` comment saying which release that SHA is (local ``./`` actions are exempt);
3. workflow-level ``permissions`` is present and grants nothing beyond ``read``/``none``
   (``read-all`` and ``write-all`` are refused; write access belongs on the one job that
   needs it);
4. a workflow started by ``pull_request_target`` checks nothing out and has no ``run:`` step:
   it runs with the base repository's token, so it must never run code from the pull
   request. Only the workflows in :data:`PULL_REQUEST_TARGET_WORKFLOWS` may use the event:
   since 2 December 2026 GitHub blocks it in public repositories unless an Actions event
   policy allows it, and the repository's policy allows it for exactly those paths;
5. Python and Node versions given to ``setup-python``, ``setup-uv`` and ``setup-node`` match
   the project: the ``requires-python`` floor of ``pyproject.toml`` and the Node major of
   ``ui/dashboard/package.json`` ``engines``;
6. dependency caches are keyed on a lockfile: ``setup-node`` with ``cache`` names a
   ``package-lock.json``, ``setup-go`` names a ``go.sum`` (or turns its cache off),
   ``setup-uv`` with a ``cache-dependency-glob`` names ``uv.lock``, and ``actions/cache``
   keys on ``hashFiles(...)``.

Three more rules hold for every workflow except those in :data:`HELD_BY_RELEASE_PR` (now
empty: the release workflows follow them too):

7. a ``concurrency`` group used by any event other than a pull request is keyed on the
   commit (``github.sha``) or the run (``github.run_id``), and only a pull request may
   cancel a run in progress. With one group per branch, a newer commit on ``main`` cancelled
   the older commit's run (so it never got a result), and a re-run of an older commit
   cancelled the newer one;
8. every ``actions/checkout`` sets ``persist-credentials: false``, so the job token is not
   left in ``.git/config`` for later steps (no workflow pushes with git);
9. no ``run:`` script interpolates ``${{ github.event.* }}``, ``${{ github.head_ref }}``,
   ``${{ inputs.* }}`` or ``${{ secrets.* }}``. The expression is pasted into the script
   before the shell parses it, so text from an issue, a branch name or a dispatch input
   would run as code. Pass the value through the step's ``env:`` and use ``"$VAR"``.

Rule 9 also holds for the ``run:`` steps (``runs.steps``) of every composite action under
``.github/actions/`` (``action.yml`` or ``action.yaml``, at any depth). A caller may feed an
action input from a branch name or an issue title, so an ``inputs.*`` expression pasted into an
action's script is the same hole as in a workflow. The only exceptions are the explicit
``(file, step, expression)`` entries of :data:`ACTION_RUN_EXPRESSION_ALLOWLIST`.
"""

from __future__ import annotations

import re
import tomllib
from json import loads
from pathlib import Path
from typing import Any

import pytest
import yaml

from docs._workflow_files import public_action_paths, public_workflow_paths

REPO = Path(__file__).resolve().parents[2]
WORKFLOWS = REPO / ".github" / "workflows"

#: Every workflow file the public repository ships. Rules 1-6 apply to all of them.
ALL_WORKFLOWS = tuple(p.name for p in public_workflow_paths(REPO))

#: Every composite-action metadata file the public repository ships, relative to the repo
#: root. Rule 9 applies to their ``run:`` steps.
ALL_ACTIONS = tuple(p.relative_to(REPO).as_posix() for p in public_action_paths(REPO))

#: ``(action file, step id or else step name, expression)`` triples that may appear in an
#: action's ``run:`` script. Each entry names one expression in one step of one file; the
#: same expression anywhere else is still a violation.
ACTION_RUN_EXPRESSION_ALLOWLIST: frozenset[tuple[str, str, str]] = frozenset(
    {
        # The capture action exists to run the caller's command: `inputs.run` IS script
        # source by contract, typed by the workflow author, and it is spliced in after
        # `nova capture ... --` on purpose. A caller must not build it from untrusted text
        # (a branch name, an issue body); the action's README says so. Every other input
        # of this action reaches bash through `env:`.
        (".github/actions/capture/action.yml", "capture", "inputs.run"),
    }
)

#: Workflows exempt from rules 7 to 9 while an open pull request changes them. Empty: every
#: workflow, the release workflows included, follows all nine rules.
HELD_BY_RELEASE_PR: frozenset[str] = frozenset()

#: Workflows that may run on ``pull_request_target``. The repository's Actions event policy
#: ("pull_request_target: CLA workflow only", Settings > Actions > Policies) allows the event
#: for these paths alone; GitHub's default policy blocks it everywhere else. Keep both in step.
PULL_REQUEST_TARGET_WORKFLOWS = frozenset({"cla.yml"})

#: The only ``cancel-in-progress`` expression allowed on a workflow that runs on more than
#: pull requests: a pull request cancels its own older run, and no other run is cancelled.
ALLOWED_CANCEL_EXPRESSIONS = frozenset({"${{ github.event_name == 'pull_request' }}"})

#: Upper bound for a job cap. GitHub's default is 360; a cap near it bounds nothing.
MAX_TIMEOUT_MINUTES = 120

#: Events whose runs may cancel each other: a newer push to the same pull request
#: supersedes the older run. Every other event keeps a result per commit.
_PR_EVENTS = frozenset({"pull_request", "pull_request_target"})

_USES = re.compile(r"^\s*(?:-\s+)?uses:\s*(?P<ref>[^\s#]+)\s*(?:#\s*(?P<comment>.*))?$")
_PINNED = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_./-]+@[0-9a-f]{40}$")
_VERSION_COMMENT = re.compile(r"^v?\d+(?:\.\d+){0,2}\b")
_EXPRESSION = re.compile(r"\$\{\{(?P<body>.*?)\}\}", re.S)
_UNTRUSTED = re.compile(r"\b(?:github\.event\.|github\.head_ref\b|inputs\.|secrets\.)")


def _load(text: str) -> dict[Any, Any]:
    doc = yaml.safe_load(text) or {}
    assert isinstance(doc, dict), "a workflow must be a YAML mapping"
    return doc


def _jobs(doc: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {name: (job or {}) for name, job in (doc.get("jobs") or {}).items()}


def _steps(doc: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    return [
        (name, step or {}) for name, job in _jobs(doc).items() for step in job.get("steps") or []
    ]


def _action(step: dict[str, Any]) -> str:
    """``owner/repo`` of a step's ``uses:``, or ``""`` for a ``run:`` step."""
    return str(step.get("uses") or "").split("@", 1)[0]


def _with(step: dict[str, Any]) -> dict[str, Any]:
    return step.get("with") or {}


def _events(doc: dict[Any, Any]) -> set[str]:
    # PyYAML reads the bare key `on` as the boolean True.
    on = doc.get("on", doc.get(True))
    if isinstance(on, str):
        return {on}
    if isinstance(on, list):
        return {str(e) for e in on}
    if isinstance(on, dict):
        return {str(e) for e in on}
    return set()


def timeout_violations(text: str) -> list[str]:
    """Jobs that run on a runner without a sane ``timeout-minutes``."""
    out = []
    for name, job in _jobs(_load(text)).items():
        if "uses" in job:  # reusable-workflow call: the called job carries its own cap
            continue
        cap = job.get("timeout-minutes")
        if not isinstance(cap, int) or isinstance(cap, bool):
            out.append(f"{name}: no integer timeout-minutes (got {cap!r})")
        elif not 0 < cap <= MAX_TIMEOUT_MINUTES:
            out.append(f"{name}: timeout-minutes {cap} outside 1..{MAX_TIMEOUT_MINUTES}")
    return out


def pin_violations(text: str) -> list[str]:
    """``uses:`` lines naming a third-party action by tag/branch, or without a version comment."""
    out = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        match = _USES.match(line)
        if not match:
            continue
        ref = match.group("ref").strip("'\"")
        if ref.startswith("./"):
            continue
        if not _PINNED.match(ref):
            out.append(f"line {lineno}: {ref} is not pinned to a full commit SHA")
            continue
        comment = (match.group("comment") or "").strip()
        if not _VERSION_COMMENT.match(comment):
            out.append(f"line {lineno}: {ref} has no '# vX.Y.Z' comment naming its release")
    return out


def permission_violations(text: str) -> list[str]:
    """Workflow-level permissions that are missing or grant more than read."""
    doc = _load(text)
    if "permissions" not in doc:
        return ["no workflow-level permissions: the token inherits the repository default"]
    perms = doc["permissions"]
    if isinstance(perms, str):
        return [f"workflow-level permissions is {perms!r}; list read scopes explicitly"]
    if not isinstance(perms, dict):
        return [f"workflow-level permissions has unexpected shape {perms!r}"]
    return [
        f"workflow-level permission {scope}: {level}"
        for scope, level in perms.items()
        if level not in ("read", "none")
    ]


def concurrency_violations(text: str) -> list[str]:
    """Concurrency groups that let one commit's run cancel or replace another commit's."""
    doc = _load(text)
    if not _events(doc) - _PR_EVENTS - {"workflow_call"}:
        return []  # pull-request-only: superseding an older run is the intent
    blocks = [("workflow", doc.get("concurrency"))]
    blocks += [(f"job {name}", job.get("concurrency")) for name, job in _jobs(doc).items()]
    out = []
    for where, block in blocks:
        if block is None:
            continue
        if isinstance(block, str):
            group, cancel = block, False
        else:
            group, cancel = str(block.get("group", "")), block.get("cancel-in-progress", False)
        per_run = "github.run_id" in group
        if not (per_run or "github.sha" in group):
            out.append(
                f"{where}: group {group!r} is shared by every run on a branch; key the "
                "non-pull-request runs on github.sha (or github.run_id)"
            )
        if cancel is True and not per_run:
            out.append(
                f"{where}: cancel-in-progress: true lets a re-run cancel another run; use "
                "${{ github.event_name == 'pull_request' }}"
            )
        elif isinstance(cancel, str):
            if " ".join(cancel.split()) not in ALLOWED_CANCEL_EXPRESSIONS:
                out.append(
                    f"{where}: cancel-in-progress {cancel!r} is not exactly "
                    "${{ github.event_name == 'pull_request' }}"
                )
    return out


def pull_request_target_violations(text: str, name: str = "cla.yml") -> list[str]:
    """A ``pull_request_target`` workflow that checks code out, runs a script, or is not
    one of :data:`PULL_REQUEST_TARGET_WORKFLOWS`."""
    doc = _load(text)
    if "pull_request_target" not in _events(doc):
        return []
    out = []
    if name not in PULL_REQUEST_TARGET_WORKFLOWS:
        out.append(
            f"{name}: uses pull_request_target, which the repository's Actions policy allows"
            " only for PULL_REQUEST_TARGET_WORKFLOWS"
        )
    for job, step in _steps(doc):
        if _action(step) == "actions/checkout":
            out.append(f"{job}: checks out code in a pull_request_target workflow")
        if "run" in step:
            out.append(f"{job}: runs a script in a pull_request_target workflow")
    return out


def toolchain_violations(text: str, python: str, node_major: str) -> list[str]:
    """``setup-*`` versions that differ from the project's Python floor or Node major."""
    out = []
    for job, step in _steps(_load(text)):
        action, args = _action(step), _with(step)
        if action in ("actions/setup-python", "astral-sh/setup-uv") and "python-version" in args:
            got = str(args["python-version"])
            if got != python:
                out.append(f"{job}: {action} python-version {got!r}, project floor is {python!r}")
        if action == "actions/setup-node":
            got = str(args.get("node-version", ""))
            if got.split(".", 1)[0] != node_major:
                out.append(f"{job}: setup-node node-version {got!r}, engines major is {node_major}")
    return out


def cache_violations(text: str) -> list[str]:
    """Dependency caches that are not keyed on a lockfile."""
    out = []
    for job, step in _steps(_load(text)):
        action, args = _action(step), _with(step)
        if action == "actions/setup-node" and args.get("cache"):
            if not str(args.get("cache-dependency-path", "")).endswith("package-lock.json"):
                out.append(f"{job}: setup-node caches without a package-lock.json key")
        elif action == "actions/setup-go" and args.get("cache", True) is not False:
            if not str(args.get("cache-dependency-path", "")).endswith("go.sum"):
                out.append(f"{job}: setup-go caches without a go.sum key")
        elif action == "astral-sh/setup-uv" and "cache-dependency-glob" in args:
            if "uv.lock" not in str(args["cache-dependency-glob"]):
                out.append(f"{job}: setup-uv cache-dependency-glob does not name uv.lock")
        elif action in ("actions/cache", "actions/cache/restore"):
            if "hashFiles(" not in str(args.get("key", "")):
                out.append(f"{job}: actions/cache key does not hash a lockfile")
    return out


def checkout_credential_violations(text: str) -> list[str]:
    """``actions/checkout`` steps that leave the job token in ``.git/config``."""
    return [
        f"{job}: actions/checkout without persist-credentials: false"
        for job, step in _steps(_load(text))
        if _action(step) == "actions/checkout"
        and _with(step).get("persist-credentials") is not False
    ]


def _untrusted_in_scripts(steps: list[tuple[str, dict[str, Any]]]) -> list[tuple[str, str]]:
    """``(where, expression)`` for every untrusted expression pasted into a ``run:`` script."""
    out = []
    for where, step in steps:
        script = step.get("run")
        if not isinstance(script, str):
            continue
        for match in _EXPRESSION.finditer(script):
            body = match.group("body").strip()
            if _UNTRUSTED.search(body):
                out.append((where, body))
    return out


def run_expression_violations(text: str) -> list[str]:
    """``run:`` scripts that paste event data, inputs or secrets into the shell source."""
    return [
        f"{job}: run: interpolates ${{{{ {body} }}}}; pass it through env:"
        for job, body in _untrusted_in_scripts(_steps(_load(text)))
    ]


def _action_steps(doc: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """A composite action's ``runs.steps``, each labelled by its ``id``, else its ``name``.

    A JavaScript or Docker action has no ``runs.steps`` and so no ``run:`` script.
    """
    runs = doc.get("runs")
    steps = runs.get("steps") if isinstance(runs, dict) else None
    out = []
    for index, step in enumerate(steps if isinstance(steps, list) else [], start=1):
        step = step or {}
        out.append((str(step.get("id") or step.get("name") or f"step {index}"), step))
    return out


def action_run_expressions(text: str) -> list[tuple[str, str]]:
    """``(step, expression)`` for every untrusted expression in an action's ``run:`` steps."""
    return _untrusted_in_scripts(_action_steps(_load(text)))


def action_run_expression_violations(
    text: str,
    path: str = "<action>",
    allowed: frozenset[tuple[str, str, str]] = frozenset(),
) -> list[str]:
    """Rule 9 for a composite action: ``run:`` steps that paste untrusted values into bash.

    ``path`` is the action file relative to the repository root; an expression is excused
    only when ``(path, step, expression)`` is exactly an entry of ``allowed``.
    """
    return [
        f"{path}: step {step!r}: run: interpolates ${{{{ {body} }}}}; pass it through env:"
        for step, body in action_run_expressions(text)
        if (path, step, body) not in allowed
    ]


def _python_floor() -> str:
    spec = tomllib.loads((REPO / "pyproject.toml").read_text())["project"]["requires-python"]
    match = re.fullmatch(r">=\s*(\d+\.\d+)", spec.strip())
    assert match, f"requires-python {spec!r} is not a plain floor; update this guard"
    return match.group(1)


def _node_major() -> str:
    engines = loads((REPO / "ui" / "dashboard" / "package.json").read_text())["engines"]["node"]
    match = re.fullmatch(r">=\s*(\d+)(?:\.\d+)*", engines.strip())
    assert match, f"ui/dashboard engines.node {engines!r} is not a plain floor; update this guard"
    return match.group(1)


# ---------------------------------------------------------------------------
# The checks themselves are right: each catches what it exists to catch.
# ---------------------------------------------------------------------------

_GOOD = """
on:
  push:
  pull_request:
permissions:
  contents: read
concurrency:
  group: x-${{ github.event_name == 'pull_request' && github.ref || github.sha }}
  cancel-in-progress: ${{ github.event_name == 'pull_request' }}
jobs:
  a:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
        with:
          persist-credentials: false
      - uses: actions/setup-node@3d3c42e5aac5ba805825da76410c181273ba90b1 # v6.0.0
        with:
          node-version: "22"
          cache: npm
          cache-dependency-path: ui/dashboard/package-lock.json
      - uses: actions/setup-python@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.1.0
        with:
          python-version: "3.12"
      - uses: ./.github/actions/capture
      - env:
          TITLE: ${{ github.event.pull_request.title }}
        run: echo "$TITLE ${{ matrix.shard }} ${{ github.sha }}"
  gate:
    uses: ./.github/workflows/require-green-ci.yml
"""


def test_a_compliant_workflow_passes_every_check() -> None:
    assert timeout_violations(_GOOD) == []
    assert pin_violations(_GOOD) == []
    assert permission_violations(_GOOD) == []
    assert concurrency_violations(_GOOD) == []
    assert pull_request_target_violations(_GOOD) == []
    assert toolchain_violations(_GOOD, "3.12", "22") == []
    assert cache_violations(_GOOD) == []
    assert checkout_credential_violations(_GOOD) == []
    assert run_expression_violations(_GOOD) == []


@pytest.mark.parametrize(
    ("job", "expected"),
    [
        ("    runs-on: ubuntu-24.04\n", "no integer timeout-minutes"),
        ("    runs-on: ubuntu-24.04\n    timeout-minutes: 0\n", "outside"),
        ("    runs-on: ubuntu-24.04\n    timeout-minutes: 360\n", "outside"),
        ("    runs-on: ubuntu-24.04\n    timeout-minutes: '10'\n", "no integer"),
        ("    runs-on: ubuntu-24.04\n    timeout-minutes: ${{ inputs.t }}\n", "no integer"),
    ],
)
def test_a_missing_or_unbounded_timeout_is_caught(job: str, expected: str) -> None:
    text = f"on: push\njobs:\n  a:\n{job}    steps: []\n"
    found = timeout_violations(text)
    assert len(found) == 1 and expected in found[0], found


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("      - uses: actions/checkout@v7\n", "not pinned"),
        ("      - uses: actions/checkout@main\n", "not pinned"),
        ("      - uses: actions/checkout@3d3c42e5\n", "not pinned"),
        ("        uses: docker://alpine:3.20\n", "not pinned"),
        ("      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1\n", "no '# vX"),
        (
            "      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # latest\n",
            "no '# vX",
        ),
    ],
)
def test_a_tag_pin_or_an_unlabelled_sha_is_caught(line: str, expected: str) -> None:
    text = "jobs:\n  a:\n    steps:\n" + line
    found = pin_violations(text)
    assert len(found) == 1 and expected in found[0], found


@pytest.mark.parametrize(
    "perms",
    [
        "permissions: read-all\n",
        "permissions: write-all\n",
        "permissions:\n  contents: write\n",
        "",
    ],
)
def test_broad_or_missing_workflow_permissions_are_caught(perms: str) -> None:
    assert permission_violations(f"on: push\n{perms}jobs: {{}}\n")


def test_empty_workflow_permissions_are_least_privilege() -> None:
    assert permission_violations("on: push\npermissions: {}\njobs: {}\n") == []


@pytest.mark.parametrize(
    ("block", "expected"),
    [
        # The shape that let a newer commit on main cancel an older one, and a re-run of
        # an older commit cancel the newer one.
        ("  group: x-${{ github.ref }}\n  cancel-in-progress: true\n", "shared by every run"),
        ("  group: x-${{ github.ref }}\n  cancel-in-progress: false\n", "shared by every run"),
        ("  group: x-${{ github.sha }}\n  cancel-in-progress: true\n", "lets a re-run cancel"),
        (
            "  group: x-${{ github.sha }}\n  cancel-in-progress: ${{ github.ref == 'x' }}\n",
            "is not exactly",
        ),
        # Names pull_request but inverted: every non-PR run would cancel.
        (
            "  group: x-${{ github.sha }}\n"
            "  cancel-in-progress: ${{ github.event_name != 'pull_request' }}\n",
            "is not exactly",
        ),
    ],
)
def test_a_branch_wide_or_cancelling_group_is_caught(block: str, expected: str) -> None:
    text = f"on: [push, pull_request]\nconcurrency:\n{block}jobs: {{}}\n"
    found = concurrency_violations(text)
    assert any(expected in f for f in found), found


def test_a_job_level_group_is_checked_too() -> None:
    text = (
        "on: schedule\njobs:\n  a:\n    concurrency:\n      group: a-${{ github.ref }}\n"
        "    steps: []\n"
    )
    assert concurrency_violations(text)


def test_a_per_run_group_may_cancel_and_a_pr_only_workflow_is_exempt() -> None:
    per_run = (
        "on: [pull_request, schedule]\nconcurrency:\n"
        "  group: x-${{ github.event.pull_request.number || github.run_id }}\n"
        "  cancel-in-progress: true\njobs: {}\n"
    )
    pr_only = (
        "on: pull_request\nconcurrency:\n  group: x-${{ github.ref }}\n"
        "  cancel-in-progress: true\njobs: {}\n"
    )
    assert concurrency_violations(per_run) == []
    assert concurrency_violations(pr_only) == []


def test_a_checkout_under_pull_request_target_is_caught() -> None:
    text = (
        "on: pull_request_target\njobs:\n  a:\n    steps:\n"
        "      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1\n"
    )
    assert pull_request_target_violations(text)


def test_a_script_under_pull_request_target_is_caught() -> None:
    text = "on: pull_request_target\njobs:\n  a:\n    steps:\n      - run: make test\n"
    assert pull_request_target_violations(text) == [
        "a: runs a script in a pull_request_target workflow"
    ]


def test_pull_request_target_outside_the_policy_allowlist_is_caught() -> None:
    text = "on: pull_request_target\njobs:\n  a:\n    steps: []\n"
    assert pull_request_target_violations(text, "cla.yml") == []
    found = pull_request_target_violations(text, "labeler.yml")
    assert found and "PULL_REQUEST_TARGET_WORKFLOWS" in found[0]


def test_the_pull_request_target_allowlist_names_real_users_of_the_event() -> None:
    """A stale entry would leave the repository policy allowing the event for nothing."""
    users = {
        name
        for name in ALL_WORKFLOWS
        if "pull_request_target" in _events(_load((WORKFLOWS / name).read_text()))
    }
    assert users == PULL_REQUEST_TARGET_WORKFLOWS


@pytest.mark.parametrize(
    ("step", "expected"),
    [
        ("uses: actions/setup-python@x\n        with:\n          python-version: '3.13'\n", "3.13"),
        ("uses: astral-sh/setup-uv@x\n        with:\n          python-version: '3.11'\n", "3.11"),
        ("uses: actions/setup-node@x\n        with:\n          node-version: '20'\n", "'20'"),
        ("uses: actions/setup-node@x\n", "''"),
    ],
)
def test_a_drifted_toolchain_version_is_caught(step: str, expected: str) -> None:
    text = f"jobs:\n  a:\n    steps:\n      - {step}"
    found = toolchain_violations(text, "3.12", "22")
    assert len(found) == 1 and expected in found[0], found


@pytest.mark.parametrize(
    "step",
    [
        "uses: actions/setup-node@x\n        with:\n          cache: npm\n",
        "uses: actions/setup-go@x\n        with:\n          go-version: '1.26'\n",
        "uses: astral-sh/setup-uv@x\n        with:\n          cache-dependency-glob: '*.txt'\n",
        "uses: actions/cache@x\n        with:\n          key: deps-${{ runner.os }}\n",
    ],
)
def test_a_cache_not_keyed_on_a_lockfile_is_caught(step: str) -> None:
    assert cache_violations(f"jobs:\n  a:\n    steps:\n      - {step}")


def test_setup_go_with_its_cache_off_needs_no_key() -> None:
    step = "uses: actions/setup-go@x\n        with:\n          cache: false\n"
    assert cache_violations(f"jobs:\n  a:\n    steps:\n      - {step}") == []


@pytest.mark.parametrize(
    "with_block",
    [
        "",
        "        with:\n          fetch-depth: 1\n",
        "        with:\n          persist-credentials: true\n",
    ],
)
def test_a_checkout_that_keeps_the_token_is_caught(with_block: str) -> None:
    text = (
        "jobs:\n  a:\n    steps:\n"
        "      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1\n"
        + with_block
    )
    assert checkout_credential_violations(text)


@pytest.mark.parametrize(
    "expression",
    [
        "github.event.issue.title",
        "github.event.pull_request.head.ref",
        "github.head_ref",
        "inputs.tag",
        "secrets.GITHUB_TOKEN",
        "github.event.comment.body || 'x'",
    ],
)
def test_untrusted_data_pasted_into_a_script_is_caught(expression: str) -> None:
    text = f"jobs:\n  a:\n    steps:\n      - run: |\n          echo ${{{{ {expression} }}}}\n"
    assert run_expression_violations(text), expression


def test_event_name_and_step_outputs_are_not_untrusted_data() -> None:
    script = "echo ${{ github.event_name }} ${{ steps.x.outputs.y }} ${{ env.GOPATH }}"
    assert run_expression_violations(f"jobs:\n  a:\n    steps:\n      - run: {script}\n") == []


def _composite(*steps: str) -> str:
    """A composite action whose ``runs.steps`` are the given step blocks."""
    return (
        "name: x\ndescription: x\ninputs:\n  x:\n    description: x\n"
        "runs:\n  using: composite\n  steps:\n" + "".join(steps)
    )


_STEP_PASTES_INPUT = (
    "    - name: Echo\n      id: echo\n      shell: bash\n      run: echo ${{ inputs.x }}\n"
)


def test_an_input_pasted_into_a_composite_action_script_is_caught() -> None:
    found = action_run_expression_violations(_composite(_STEP_PASTES_INPUT), "a/action.yml")
    assert found == [
        "a/action.yml: step 'echo': run: interpolates ${{ inputs.x }}; pass it through env:"
    ]


@pytest.mark.parametrize(
    "expression",
    ["inputs.x", "github.event.issue.title", "github.head_ref", "secrets.TOKEN"],
)
def test_untrusted_data_in_a_composite_action_block_script_is_caught(expression: str) -> None:
    step = (
        f"    - shell: bash\n      run: |\n        set -e\n        echo ${{{{ {expression} }}}}\n"
    )
    found = action_run_expression_violations(_composite(step))
    # An unlabelled step is named by its position, so the message still points at it.
    assert found == [
        f"<action>: step 'step 1': run: interpolates ${{{{ {expression} }}}}; pass it through env:"
    ]


def test_an_input_passed_through_env_is_not_flagged() -> None:
    step = (
        "    - name: Echo\n      shell: bash\n      env:\n        X: ${{ inputs.x }}\n"
        '      run: echo "$X" ${{ steps.a.outputs.b }} ${{ github.action_path }}\n'
        "    - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1\n"
        "      with:\n        ref: ${{ inputs.x }}\n"
    )
    assert action_run_expression_violations(_composite(step)) == []


def test_an_action_without_composite_steps_has_nothing_to_check() -> None:
    node = "name: x\ndescription: x\nruns:\n  using: node24\n  main: index.js\n"
    assert action_run_expression_violations(node) == []


def test_the_action_allowlist_excuses_one_expression_in_one_step_of_one_file() -> None:
    allowed = frozenset({("a/action.yml", "echo", "inputs.x")})
    text = _composite(_STEP_PASTES_INPUT)
    assert action_run_expression_violations(text, "a/action.yml", allowed) == []
    # The same step in another file, the same expression in another step, and another
    # input in the allowed step are all still caught.
    assert action_run_expression_violations(text, "b/action.yml", allowed)
    other_step = _STEP_PASTES_INPUT.replace("id: echo", "id: other")
    assert action_run_expression_violations(_composite(other_step), "a/action.yml", allowed)
    other_input = _STEP_PASTES_INPUT.replace("inputs.x }}", "inputs.x }} ${{ inputs.y }}")
    found = action_run_expression_violations(_composite(other_input), "a/action.yml", allowed)
    assert len(found) == 1 and "inputs.y" in found[0], found


# ---------------------------------------------------------------------------
# The repository's workflows satisfy them.
# ---------------------------------------------------------------------------


def test_the_sweep_is_not_vacuous() -> None:
    assert len(ALL_WORKFLOWS) >= 20, ALL_WORKFLOWS
    assert {"ci.yml", "cla.yml", "scorecard.yml"} <= set(ALL_WORKFLOWS)
    missing = sorted(HELD_BY_RELEASE_PR - set(ALL_WORKFLOWS))
    assert not missing, f"renamed or removed; update HELD_BY_RELEASE_PR and docs/ci.md: {missing}"
    checkouts = sum(
        _action(step) == "actions/checkout"
        for name in ALL_WORKFLOWS
        for _, step in _steps(_load((WORKFLOWS / name).read_text()))
    )
    assert checkouts >= 30, f"expected every checkout step, counted {checkouts}"


@pytest.mark.parametrize("name", ALL_WORKFLOWS)
def test_workflow_jobs_have_timeouts(name: str) -> None:
    found = timeout_violations((WORKFLOWS / name).read_text())
    assert not found, f"{name}: " + "; ".join(found)


@pytest.mark.parametrize("name", ALL_WORKFLOWS)
def test_workflow_actions_are_sha_pinned(name: str) -> None:
    found = pin_violations((WORKFLOWS / name).read_text())
    assert not found, f"{name}: " + "; ".join(found)


@pytest.mark.parametrize("name", ALL_WORKFLOWS)
def test_workflow_defaults_to_read_only(name: str) -> None:
    found = permission_violations((WORKFLOWS / name).read_text())
    assert not found, f"{name}: " + "; ".join(found)


@pytest.mark.parametrize("name", sorted(set(ALL_WORKFLOWS) - HELD_BY_RELEASE_PR))
def test_workflow_runs_never_cancel_another_commit(name: str) -> None:
    found = concurrency_violations((WORKFLOWS / name).read_text())
    assert not found, f"{name}: " + "; ".join(found)


@pytest.mark.parametrize("name", ALL_WORKFLOWS)
def test_pull_request_target_never_checks_out_code(name: str) -> None:
    found = pull_request_target_violations((WORKFLOWS / name).read_text(), name)
    assert not found, f"{name}: " + "; ".join(found)


@pytest.mark.parametrize("name", ALL_WORKFLOWS)
def test_workflow_toolchains_match_the_project(name: str) -> None:
    found = toolchain_violations((WORKFLOWS / name).read_text(), _python_floor(), _node_major())
    assert not found, f"{name}: " + "; ".join(found)


@pytest.mark.parametrize("name", ALL_WORKFLOWS)
def test_workflow_caches_are_keyed_on_lockfiles(name: str) -> None:
    found = cache_violations((WORKFLOWS / name).read_text())
    assert not found, f"{name}: " + "; ".join(found)


@pytest.mark.parametrize("name", sorted(set(ALL_WORKFLOWS) - HELD_BY_RELEASE_PR))
def test_checkout_does_not_persist_the_token(name: str) -> None:
    found = checkout_credential_violations((WORKFLOWS / name).read_text())
    assert not found, f"{name}: " + "; ".join(found)


@pytest.mark.parametrize("name", sorted(set(ALL_WORKFLOWS) - HELD_BY_RELEASE_PR))
def test_run_scripts_take_untrusted_values_through_env(name: str) -> None:
    found = run_expression_violations((WORKFLOWS / name).read_text())
    assert not found, f"{name}: " + "; ".join(found)


def test_the_action_sweep_is_not_vacuous() -> None:
    assert {
        ".github/actions/capture/action.yml",
        ".github/actions/scan-candidate/action.yml",
    } <= set(ALL_ACTIONS), ALL_ACTIONS
    scripts = sum(
        isinstance(step.get("run"), str)
        for path in ALL_ACTIONS
        for _, step in _action_steps(_load((REPO / path).read_text()))
    )
    assert scripts >= 5, f"expected every composite run: step, counted {scripts}"


@pytest.mark.parametrize("path", ALL_ACTIONS)
def test_action_run_scripts_take_untrusted_values_through_env(path: str) -> None:
    found = action_run_expression_violations(
        (REPO / path).read_text(), path, ACTION_RUN_EXPRESSION_ALLOWLIST
    )
    assert not found, "; ".join(found)


@pytest.mark.parametrize("entry", sorted(ACTION_RUN_EXPRESSION_ALLOWLIST))
def test_every_action_allowlist_entry_is_still_used(entry: tuple[str, str, str]) -> None:
    """A stale entry would silently excuse the expression if it came back later."""
    path, step, expression = entry
    assert path in ALL_ACTIONS, f"{path} is gone; drop it from ACTION_RUN_EXPRESSION_ALLOWLIST"
    used = action_run_expressions((REPO / path).read_text())
    assert (step, expression) in used, f"{entry} no longer occurs; drop it from the allowlist"


@pytest.mark.parametrize("name", ALL_WORKFLOWS)
def test_the_ci_doc_lists_every_workflow(name: str) -> None:
    """docs/ci.md is the matrix; a workflow it does not list has no audit record."""
    assert f"`{name}`" in (REPO / "docs" / "ci.md").read_text(), f"add {name} to docs/ci.md"
