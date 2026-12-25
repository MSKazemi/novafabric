"""A SQL store that a route module uses must be declared in ``STORE_TENANCY`` (ADR-0229 D1).

The rule reads the source, so it needs no list of route modules and no judgement:
a module that ``serve`` or ``server`` imports, directly or through other modules, and
that defines a SQL table, is a store.

It sees SQL stores only. A store made of plain files (saved views, ratchet state, a
folder of bundles) has no such mark, and has to be declared by whoever adds it.
"""

from __future__ import annotations

import ast
import re
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

import novafabric
from novafabric.serve.tenancy import STORE_TENANCY

_SRC = Path(novafabric.__file__).parent.parent
_SQL_TABLE = re.compile(r"CREATE\s+(?:VIRTUAL\s+)?TABLE", re.IGNORECASE)

#: A module with its own table that belongs to a store declared under another module.
_PART_OF_ANOTHER_STORE = {
    # The metadata store is declared by its row-level security rules. Both backends
    # filter reads and tenant deletes by ``tenant_id``; the other two modules change
    # the schema of those same tables.
    "novafabric.metadata_store.sqlite": "metadata_store",
    "novafabric.metadata_store.postgres": "metadata_store",
    "novafabric.metadata_store._signature_key": "metadata_store",
    "novafabric.metadata_store.version_table": "metadata_store",
    "novafabric.object_capsule_store.rebuild": "object_capsule_store",
    # The upload queue of the object store: every row carries the tenant of its capsule.
    "novafabric.object_capsule_store.local_wal": "object_capsule_store",
    # A cache over the session manifests, with no tenant column either.
    "novafabric.session.index": "sessions",
}

#: A module whose tables live in memory, for one question, so there is no store to declare.
_KEEPS_NOTHING = {"novafabric.query.engine"}


def _file_of(module: str) -> Path | None:
    path = _SRC.joinpath(*module.split("."))
    for candidate in (path / "__init__.py", path.with_suffix(".py")):
        if candidate.is_file():
            return candidate
    return None


def _imports(module: str) -> Iterator[tuple[str, str | None]]:
    """``(module, name)`` for every import in *module*, those inside functions included."""
    source = _file_of(module)
    assert source is not None, module
    package = module.split(".")
    if source.name != "__init__.py":
        package = package[:-1]
    for node in ast.walk(ast.parse(source.read_text(encoding="utf-8"))):
        if isinstance(node, ast.ImportFrom):
            parts = package[: len(package) - node.level + 1] if node.level else []
            target = ".".join(parts + ([node.module] if node.module else []))
            for alias in node.names:
                yield target, alias.name
        elif isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name, None


def _reached(module: str, name: str | None) -> str | None:
    """The module an import names: the submodule when *name* is one, else *module*."""
    if not module.startswith("novafabric"):
        return None
    if name and _file_of(f"{module}.{name}"):
        return f"{module}.{name}"
    return module if _file_of(module) else None


def _modules_behind_the_routes() -> set[str]:
    """``serve``, ``server`` and all they import, through any number of modules.

    The source is parsed, never imported. Each module is read once, so the walk ends,
    import cycles included. A parent package that Python runs on the way to a submodule
    is not followed: no import names what it re-exports.
    """
    used = set()
    for part in ("serve", "server"):
        for path in (_SRC / "novafabric" / part).rglob("*.py"):
            names = path.relative_to(_SRC).with_suffix("").parts
            used.add(".".join(names[:-1] if path.name == "__init__.py" else names))
    unread = list(used)
    while unread:
        for target, name in _imports(unread.pop()):
            found = _reached(target, name)
            if found and found not in used:
                used.add(found)
                unread.append(found)
    return used


def _sql_stores() -> set[str]:
    found = set()
    for module in _modules_behind_the_routes():
        source = _file_of(module)
        assert source is not None, module
        if _SQL_TABLE.search(source.read_text(encoding="utf-8")):
            found.add(module)
    return found


def test_every_sql_store_behind_the_routes_is_declared() -> None:
    declared = {decl.module for decl in STORE_TENANCY.values()}
    missing = sorted(_sql_stores() - declared - set(_PART_OF_ANOTHER_STORE) - _KEEPS_NOTHING)

    assert not missing, (
        f"serve or server imports these SQL stores and STORE_TENANCY does not declare them: "
        f"{missing}. Declare each one in serve/tenancy.py."
    )


def test_the_scan_reaches_the_stores_it_is_meant_to() -> None:
    """A scan that found nothing would pass the test above."""
    found = _sql_stores()

    # Imported inside a route function, at module level, and through a package.
    assert "novafabric.server.rbac_store" in found
    assert "novafabric.server.api_keys" in found
    assert "novafabric.jobs.store" in found
    assert "novafabric.query.content_index" in found
    # Three imports away: a route, ``retention.external``, the PostgreSQL backend.
    assert "novafabric.metadata_store.version_table" in found
    # The store that a walk of one import missed.
    assert "novafabric.trust.novaseal.nonce_store" in found


def test_a_store_several_imports_away_from_a_route_is_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The route imports ``middle``, which reaches the store through a package: and a cycle."""
    tree = {
        "__init__.py": "",
        "serve/__init__.py": "",
        "serve/routes.py": "def route() -> None:\n    from novafabric.middle import thing\n",
        "server/__init__.py": "",
        "middle.py": "from novafabric.deeper import thing\n",
        "deeper/__init__.py": "from .inner import thing\n",
        "deeper/inner.py": "from .. import store\n",
        "store.py": 'from novafabric import middle\nDDL = "CREATE TABLE t (x)"\n',
        "unused.py": 'DDL = "CREATE TABLE u (x)"\n',
    }
    for name, source in tree.items():
        path = tmp_path / "novafabric" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")
    monkeypatch.setattr(sys.modules[__name__], "_SRC", tmp_path)

    assert _sql_stores() == {"novafabric.store"}


def test_the_exceptions_are_still_needed() -> None:
    found = _sql_stores()

    for module, store in _PART_OF_ANOTHER_STORE.items():
        assert module in found, f"{module} no longer needs an exception"
        assert store in STORE_TENANCY
    assert _KEEPS_NOTHING <= found


def test_a_module_that_keeps_nothing_only_opens_memory_databases() -> None:
    for module in _KEEPS_NOTHING:
        source = _file_of(module)
        assert source is not None, module
        opened = {
            ast.unparse(node.args[0])
            for node in ast.walk(ast.parse(source.read_text(encoding="utf-8")))
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "connect"
        }
        assert opened == {"':memory:'"}, module
