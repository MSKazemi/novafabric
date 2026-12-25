"""A SQL store that a route module uses must be declared in ``STORE_TENANCY`` (ADR-0229 D1).

The rule reads the source, so it needs no list of route modules and no judgement:
a module that ``serve`` or ``server`` imports, and that defines a SQL table, is a store.

It sees SQL stores only. A store made of plain files (saved views, ratchet state, a
folder of bundles) has no such mark, and has to be declared by whoever adds it.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from pathlib import Path

import novafabric
from novafabric.serve.tenancy import STORE_TENANCY

_SRC = Path(novafabric.__file__).parent.parent
_SQL_TABLE = re.compile(r"CREATE\s+(?:VIRTUAL\s+)?TABLE", re.IGNORECASE)

#: A module with its own table that belongs to a store declared under another module.
_PART_OF_ANOTHER_STORE = {
    "novafabric.object_capsule_store.rebuild": "object_capsule_store",
}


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


def _defining(module: str, name: str | None, seen: frozenset[str] = frozenset()) -> set[str]:
    """The modules an import reaches: a package is followed to where *name* comes from."""
    if not module.startswith("novafabric") or (source := _file_of(module)) is None:
        return set()
    if name and _file_of(f"{module}.{name}"):
        return {f"{module}.{name}"}
    if name and source.name == "__init__.py" and module not in seen:
        for target, imported in _imports(module):
            if imported == name:
                return {module} | _defining(target, imported, seen | {module})
    return {module}


def _modules_behind_the_routes() -> set[str]:
    own = set()
    for part in ("serve", "server"):
        for path in (_SRC / "novafabric" / part).rglob("*.py"):
            names = path.relative_to(_SRC).with_suffix("").parts
            own.add(".".join(names[:-1] if path.name == "__init__.py" else names))
    used = set(own)
    for module in own:
        for target, name in _imports(module):
            used |= _defining(target, name)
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
    missing = sorted(_sql_stores() - declared - set(_PART_OF_ANOTHER_STORE))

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


def test_the_exceptions_are_still_needed() -> None:
    found = _sql_stores()

    for module, store in _PART_OF_ANOTHER_STORE.items():
        assert module in found, f"{module} no longer needs an exception"
        assert store in STORE_TENANCY
