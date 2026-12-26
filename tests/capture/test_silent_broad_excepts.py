"""A broad ``except`` in ``capture/`` or ``trust/`` must not be silent without a reason.

"Silent" means the handler re-raises nothing, calls nothing and never looks at the
exception: the failure leaves no trace. Where that is right, a comment on the
``except`` line or in the handler says why. ``# noqa`` and ``# type:`` markers are
instructions to tools, not reasons.
"""
from __future__ import annotations

import ast
import io
import re
import tokenize
from pathlib import Path

import pytest

import novafabric

_PACKAGE = Path(novafabric.__file__).parent
_BROAD = {"Exception", "BaseException"}
_TOOL_MARKER = re.compile(r"(noqa(:\s*[A-Z]+\d+([,\s]+[A-Z]+\d+)*)?|type:\s*ignore(\[[^\]]*\])?"
                          r"|pragma:\s*no (cover|branch))")


def _is_broad(handler: ast.ExceptHandler) -> bool:
    if handler.type is None:
        return True
    named = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
    return any(isinstance(n, ast.Name) and n.id in _BROAD for n in named)


def _is_silent(handler: ast.ExceptHandler) -> bool:
    for node in (n for statement in handler.body for n in ast.walk(statement)):
        if isinstance(node, (ast.Raise, ast.Call)):
            return False
        if isinstance(node, ast.Name) and node.id == handler.name:
            return False
    return True


def silent_without_reason(source: str) -> list[int]:
    """Line numbers of the silent broad handlers in *source* that give no reason."""
    reasoned = set()
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type != tokenize.COMMENT:
            continue
        if re.search(r"[A-Za-z]{3}", _TOOL_MARKER.sub("", token.string)):
            reasoned.add(token.start[0])
    found = []
    for node in ast.walk(ast.parse(source)):
        if not (isinstance(node, ast.ExceptHandler) and _is_broad(node) and _is_silent(node)):
            continue
        last = node.body[-1].end_lineno or node.body[-1].lineno
        if not reasoned.intersection(range(node.lineno, last + 1)):
            found.append(node.lineno)
    return sorted(found)


@pytest.mark.parametrize("area", ["capture", "trust"])
def test_every_silent_broad_except_says_why(area: str) -> None:
    files = sorted((_PACKAGE / area).rglob("*.py"))
    assert files, f"no sources found under {area}/"
    offenders = [
        f"{path.relative_to(_PACKAGE).as_posix()}:{line}"
        for path in files
        for line in silent_without_reason(path.read_text(encoding="utf-8"))
    ]
    assert not offenders, (
        "silent broad except without a reason; record the failure, or say in a comment "
        "why it needs no record: " + ", ".join(offenders)
    )


@pytest.mark.parametrize(
    "handler",
    [
        "except Exception:\n    pass\n",
        "except BaseException:\n    pass\n",
        "except:\n    pass\n",
        "except (ImportError, Exception):\n    x = None\n",
        "except Exception as exc:\n    pass\n",
        "except Exception:  # noqa: BLE001\n    pass\n",
        "except Exception:  # type: ignore[misc]  # pragma: no cover\n    pass\n",
    ],
)
def test_the_guard_reports_a_silent_handler(handler: str) -> None:
    assert silent_without_reason(f"try:\n    x = 1\n{handler}") == [3]


@pytest.mark.parametrize(
    "handler",
    [
        "except OSError:\n    pass\n",
        "except Exception:\n    raise\n",
        "except Exception:\n    log.debug('x', exc_info=True)\n",
        "except Exception as exc:\n    error = exc\n",
        "except Exception:  # noqa: BLE001 -- the probe is optional\n    pass\n",
        "except Exception:\n    # the probe is optional\n    pass\n",
        "except Exception:\n    pass  # the probe is optional\n",
    ],
)
def test_the_guard_accepts_a_recorded_or_explained_handler(handler: str) -> None:
    assert silent_without_reason(f"try:\n    x = 1\n{handler}") == []
