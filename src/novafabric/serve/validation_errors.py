"""A ``422`` answer for request validation, with a fixed upper size.

The handler lists at most :data:`MAX_ERRORS` errors, leaves out a repeated value over
:data:`MAX_ECHO_CHARS` of JSON or one that holds a PEM private key, and cuts a location
key at 200 characters; an answer none of these touches is the framework's. A value nested
deeper than
:data:`MAX_ECHO_DEPTH` is left out too, and what a JSON answer cannot carry
(``NaN``, ``Infinity``, a lone surrogate) is repeated as text. Request models with lists
declare ``FailFast``, so each reports its first invalid item only.
"""

from __future__ import annotations

import json
import math
from typing import Any, Final

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

__all__ = [
    "MAX_ECHO_CHARS",
    "MAX_ECHO_DEPTH",
    "MAX_ERRORS",
    "install_bounded_validation_errors",
]

MAX_ERRORS: Final[int] = 100
MAX_ECHO_CHARS: Final[int] = 2000
# Both encoders below recurse once or more per level.
MAX_ECHO_DEPTH: Final[int] = 64
_OMITTED: Final[str] = "[omitted: too large to repeat]"
_SECRET: Final[str] = "[omitted: a private key is not repeated]"


def _fits(value: Any) -> bool:
    """Whether *value*, written as JSON, is within the echo limit.

    Stops looking once it is not, and never writes out something long to find out.
    """
    budget = MAX_ECHO_CHARS
    pending = [(value, 0)]
    while pending:
        node, depth = pending.pop()
        if depth > MAX_ECHO_DEPTH:
            return False
        if isinstance(node, bytes):
            node = node[: budget + 1].decode("utf-8", "replace")
        if isinstance(node, str):
            # Escaping lengthens a string, so a short one is measured as written.
            budget -= len(node) if len(node) > budget else len(json.dumps(node, ensure_ascii=False))
        elif isinstance(node, (dict, list, tuple)):
            budget -= len(node) + 1
            if budget < 0:
                return False
            if isinstance(node, dict):
                pending.extend((item, depth + 1) for item in node.keys())
                pending.extend((item, depth + 1) for item in node.values())
            else:
                pending.extend((item, depth + 1) for item in node)
        elif isinstance(node, int):
            budget -= node.bit_length() // 3 + 2  # never fewer than its digits
        else:
            budget -= len(repr(node))
        if budget < 0:
            return False
    return True


def _json_safe(node: Any) -> Any:
    """*node* (already encoded and bounded) as something a JSON answer can hold."""
    if isinstance(node, str):
        return node.encode("utf-8", "backslashreplace").decode("utf-8")
    if isinstance(node, float) and not math.isfinite(node):
        return str(node)
    if isinstance(node, dict):
        return {_json_safe(key): _json_safe(item) for key, item in node.items()}
    if isinstance(node, list):
        return [_json_safe(item) for item in node]
    return node


def _bounded(error: dict[str, Any]) -> dict[str, Any]:
    out = dict(error)
    for key in ("input", "ctx"):
        if key not in out:
            continue
        if not _fits(out[key]):
            out[key] = _OMITTED
        elif "PRIVATE KEY-----" in repr(out[key]):  # pasted where a public one was asked
            out[key] = _SECRET
    msg = out.get("msg")
    if isinstance(msg, str) and len(msg) > MAX_ECHO_CHARS:
        out["msg"] = msg[:MAX_ECHO_CHARS]
    # A location holds keys taken from the request.
    out["loc"] = [
        part[:200] if isinstance(part, str) else part for part in out.get("loc", ())
    ]
    return out


async def _handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    errors = exc.errors()
    content: dict[str, Any] = {
        "detail": jsonable_encoder([_bounded(error) for error in errors[:MAX_ERRORS]])
    }
    content = _json_safe(content)
    if len(errors) > MAX_ERRORS:
        content["errors_omitted"] = len(errors) - MAX_ERRORS
    return JSONResponse(status_code=422, content=content)


def install_bounded_validation_errors(app: FastAPI) -> None:
    """Answer *app*'s request-validation errors within the limits above."""
    app.add_exception_handler(RequestValidationError, _handler)  # type: ignore[arg-type]
