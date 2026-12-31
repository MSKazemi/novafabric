"""No test starts a container around the helpers that pull its image with retries.

``tests/_docker_image.py`` pulls lazily, on first use, so each CI shard pulls only what it
runs. That holds only while every ``docker run`` goes through ``run_docker(..., image=...)``
and every testcontainer through ``started_container``. Containers that the product's own
Docker runner starts are not seen here.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parents[1]
HELPER = TESTS / "_docker_image.py"
_PULLS = ("run", "create", "pull")
_WRAPPERS = ("docker", "_docker", "run_docker")


def _name(func: ast.expr) -> str:
    return func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")


def _is_docker_argv(node: ast.AST) -> bool:
    if not isinstance(node, (ast.List, ast.Tuple)) or len(node.elts) < 2:
        return False
    head = [e.value if isinstance(e, ast.Constant) else None for e in node.elts[:2]]
    return head[0] == "docker" and head[1] in _PULLS


def _container_classes(tree: ast.Module) -> set[str]:
    return {
        alias.asname or alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("testcontainers")
        for alias in node.names
        if alias.name.endswith("Container")
    }


def problems(source: str) -> list[str]:
    tree = ast.parse(source)
    found: list[str] = []
    classes = _container_classes(tree)
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)]
    # The callables handed to ``started_container``, which pulls before it starts them.
    handed = [arg for call in calls if _name(call.func) == "started_container" for arg in call.args]
    named = {arg.id for arg in handed if isinstance(arg, ast.Name)}
    inside: list[ast.AST] = [a for a in handed if isinstance(a, ast.Lambda)]
    inside += [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name in named]
    covered = {id(n) for scope in inside for n in ast.walk(scope)}
    for node in ast.walk(tree):
        values = node.args if isinstance(node, ast.Call) else []
        if isinstance(node, ast.Assign):
            values = [node.value]
        for value in values:
            if _is_docker_argv(value):
                found.append(f"line {value.lineno}: a bare `docker` argv; use run_docker")
    for call in calls:
        name = _name(call.func)
        if name in classes and id(call) not in covered:
            found.append(f"line {call.lineno}: {name} outside started_container")
        if name in _WRAPPERS and call.args:
            first = call.args[0]
            runs = isinstance(first, ast.Starred) or (
                isinstance(first, ast.Constant) and first.value in _PULLS[:2]
            )
            if runs and not any(k.arg == "image" for k in call.keywords):
                found.append(f"line {call.lineno}: {name}(run ...) without image=")
    return found


def test_every_test_docker_call_goes_through_the_pulling_helpers() -> None:
    found = [
        f"{path.relative_to(TESTS)} {problem}"
        for path in sorted(TESTS.rglob("*.py"))
        if path != HELPER and path.relative_to(TESTS).parts[0] not in ("docs", "fixtures")
        for problem in problems(path.read_text(encoding="utf-8"))
    ]
    assert not found, "\n".join(found)


@pytest.mark.parametrize(
    "source",
    [
        'subprocess.run(["docker", "run", "--rm", "x:1"])',
        'argv = ["docker", "pull", "x:1"]',
        '_docker("run", "-d", "x:1")',
        'oci.docker(*args, "true")',
        "from testcontainers.community.postgres import PostgresContainer\nPostgresContainer('x:1').start()",
    ],
)
def test_the_scan_sees_a_way_around(source: str) -> None:
    assert problems(source)


@pytest.mark.parametrize(
    "source",
    [
        '_docker("run", "-d", "x:1", image="x:1")',
        '_docker("rm", "-f", name)',
        'assert argv == ["docker", "run", "x:1"]',
        "from testcontainers.core.container import DockerContainer\n"
        "started_container('x', lambda: DockerContainer('x:1'))",
    ],
)
def test_the_scan_accepts_the_helpers(source: str) -> None:
    assert not problems(source)
