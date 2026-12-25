"""A base ``pip install novafabric`` (no extras): every command works or names the extra.

Missing packages are simulated in-process with a meta-path blocker, so no second
virtualenv is needed.
"""

from __future__ import annotations

import ast
import importlib.abc
import sys
import tomllib
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli._missing_extra import MODULE_EXTRAS, missing_extra_message
from novafabric.cli.introspect import walk_commands
from novafabric.cli.main import app

ROOT = Path(__file__).resolve().parents[2]
_PREFIXES = tuple(MODULE_EXTRAS)


def _blocked(name: str) -> bool:
    return any(name == p or name.startswith(p + ".") for p in _PREFIXES)


class _Blocker(importlib.abc.MetaPathFinder):
    def find_spec(self, name: str, path: Sequence[str] | None, target: object = None) -> None:
        if _blocked(name):
            raise ModuleNotFoundError(f"No module named {name!r}", name=name)
        return None


@contextmanager
def _no_extras() -> Iterator[None]:
    """Hide every optional package and every module that was built on one."""
    saved = dict(sys.modules)
    blocker = _Blocker()
    for name in list(sys.modules):
        if _blocked(name) or name.startswith(("novafabric.serve", "novafabric.server")):
            del sys.modules[name]
    sys.meta_path.insert(0, blocker)
    try:
        yield
    finally:
        sys.meta_path.remove(blocker)
        # Put the original objects back: a re-imported module would get fresh
        # class and ContextVar identities and break later tests.
        added = [name for name in sys.modules if name not in saved]
        for name in added:
            del sys.modules[name]
        sys.modules.update(saved)
        # Importing a submodule also binds it on its parent package; undo that
        # too, or ``novafabric.server`` keeps pointing at the re-imported copy.
        for name in [*added, *saved]:
            parent, _, child = name.rpartition(".")
            if parent.split(".")[0] != "novafabric" or parent not in sys.modules:
                continue
            if name in saved:
                setattr(sys.modules[parent], child, saved[name])
            elif child in vars(sys.modules[parent]):
                delattr(sys.modules[parent], child)


def test_every_command_shows_help_without_extras() -> None:
    paths = [path.split()[1:] for path, _ in walk_commands(app, include_hidden=True)]
    assert len(paths) > 100
    runner = CliRunner()
    failed = []
    with _no_extras():
        for path in paths:
            result = runner.invoke(app, [*path, "--help"])
            if result.exit_code != 0:
                failed.append((" ".join(path), repr(result.exception)))
    assert failed == []


@pytest.mark.parametrize(
    ("args", "extra"),
    [
        (["serve", "--experimental"], "serve"),
        (["server", "assign-role", "alice", "reader"], "server"),
        (["server", "usage", "reconcile"], "server"),
    ],
)
def test_command_needing_an_extra_names_it(args: list[str], extra: str) -> None:
    with _no_extras():
        result = CliRunner().invoke(app, args)
    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert f"{extra}]" in result.output


def test_assign_role_writes_nothing_when_refused(tmp_path: Path) -> None:
    db = tmp_path / "rbac.db"
    with _no_extras():
        CliRunner().invoke(
            app, ["server", "assign-role", "alice", "reader", "--db-path", str(db)]
        )
    assert not db.exists()


def test_create_app_names_the_serve_extra(tmp_path: Path) -> None:
    with _no_extras():
        from novafabric.serve import create_app

        with pytest.raises(ImportError, match=r"novafabric\[serve\]"):
            create_app(token="t", capsule_dir=tmp_path)


def test_unrelated_import_error_is_not_disguised() -> None:
    assert missing_extra_message(ImportError("boom", name="novafabric.typo"), None) is None


def test_every_named_extra_is_declared() -> None:
    declared = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    extras = set(declared["project"]["optional-dependencies"])
    assert {e for names in MODULE_EXTRAS.values() for e in names} <= extras


def test_every_package_the_cli_imports_is_base_or_mapped() -> None:
    """A new optional import in a command must be given an extra."""
    base = {
        "novafabric", "typer", "click", "pydantic", "yaml", "rich", "opentelemetry", "httpx",
        "jinja2", "ulid", "jsonschema", "deepdiff", "cryptography", "jcs", "networkx",
        "pydantic_core",  # pydantic pins it and cannot be imported without it
    }
    unmapped = set()
    for source in (ROOT / "src" / "novafabric" / "cli").rglob("*.py"):
        for node in ast.walk(ast.parse(source.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                names = [node.module]
            else:
                continue
            for name in names:
                top = name.split(".")[0]
                if top not in sys.stdlib_module_names | base | set(_PREFIXES):
                    unmapped.add(top)
    assert unmapped == set()
