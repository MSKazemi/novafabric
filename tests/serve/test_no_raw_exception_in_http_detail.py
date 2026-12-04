"""No HTTP error detail repeats the text of a library or OS exception.

``nova serve`` and ``nova server`` answer many failures with ``HTTPException(detail=...)``.
When the caught exception is a broad or library class (``Exception``, ``OSError``,
``sqlite3.Error``, ``RuntimeError`` ...), its text can carry server internals:
filesystem paths, SQL, hostnames, connection strings. Such a handler must build the
detail with :mod:`novafabric.serve.safe_errors` (``client_error_text`` /
``withheld_text``), which logs the text under a reference and returns fixed text.

NovaFabric's own named exceptions carry messages written for the caller and are not
restricted here.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[2] / "src" / "novafabric"
SCANNED = sorted([*(SRC / "serve").rglob("*.py"), *(SRC / "server").rglob("*.py")])

#: Exception classes whose text is not written by NovaFabric for the caller.
BROAD = frozenset(
    {
        "Exception",
        "BaseException",
        "OSError",
        "IOError",
        "EnvironmentError",
        "PermissionError",
        "FileNotFoundError",
        "RuntimeError",
        "sqlite3.Error",
        "sqlite3.DatabaseError",
        "sqlite3.OperationalError",
        "sqlite3.IntegrityError",
        "Error",
        "DatabaseError",
        "OperationalError",
    }
)

#: Calls that make an exception's text safe for a response.
SAFE_CALLS = frozenset({"client_error_text", "withheld_text"})


def _names(node: ast.expr | None) -> set[str]:
    if node is None:
        return set()
    items = node.elts if isinstance(node, ast.Tuple) else [node]
    return {ast.unparse(item) for item in items}


def _uses_raw(expr: ast.AST, var: str) -> bool:
    """True when *expr* reads *var* outside a safe_errors call."""
    if isinstance(expr, ast.Call) and getattr(expr.func, "id", None) in SAFE_CALLS:
        return False
    if isinstance(expr, ast.Name) and expr.id == var:
        return True
    return any(_uses_raw(child, var) for child in ast.iter_child_nodes(expr))


def violations(source: str, filename: str = "<src>") -> list[str]:
    out = []
    for handler in ast.walk(ast.parse(source)):
        if not isinstance(handler, ast.ExceptHandler) or handler.name is None:
            continue
        if not (_names(handler.type) & BROAD):
            continue
        for node in ast.walk(ast.Module(body=handler.body, type_ignores=[])):
            if not (isinstance(node, ast.Call) and ast.unparse(node.func).endswith("HTTPException")):
                continue
            detail = next((kw.value for kw in node.keywords if kw.arg == "detail"), None)
            if detail is not None and _uses_raw(detail, handler.name):
                out.append(f"{filename}:{node.lineno}")
    return out


def test_a_raw_exception_detail_is_caught() -> None:
    src = (
        "try:\n    f()\nexcept OSError as exc:\n"
        "    raise HTTPException(status_code=500, detail=f'write failed: {exc}')\n"
    )
    assert violations(src) == ["<src>:4"]


def test_safe_errors_and_own_exceptions_pass() -> None:
    src = (
        "try:\n    f()\nexcept Exception as exc:\n"
        "    raise HTTPException(500, detail=client_error_text(exc, where='x'))\n"
        "try:\n    f()\nexcept ViewError as exc:\n"
        "    raise HTTPException(422, detail=str(exc))\n"
    )
    assert violations(src) == []


def test_the_sweep_is_not_vacuous() -> None:
    assert len(SCANNED) > 50
    assert any(p.name == "app.py" for p in SCANNED)


@pytest.mark.parametrize("path", SCANNED, ids=lambda p: str(p.relative_to(SRC)))
def test_no_http_detail_repeats_a_library_exception(path: Path) -> None:
    found = violations(path.read_text(encoding="utf-8"), str(path.relative_to(SRC)))
    assert not found, "use serve.safe_errors.client_error_text / withheld_text: " + ", ".join(found)
