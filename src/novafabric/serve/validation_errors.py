"""A ``422`` answer for request validation, with a fixed upper size.

The handler lists at most :data:`MAX_ERRORS` errors, leaves out a repeated value over
:data:`MAX_ECHO_CHARS` of JSON, and cuts a location key at 200 characters; an answer
none of these touches is the framework's. It also leaves out a value that may hold a
private key: everything refused at a field that takes a key, and elsewhere a private key
it can recognise (PEM, a JWK with ``d``, DER or OpenSSH as base64 or hex). The bare 32
bytes of a key in another field look like any digest and are repeated. A value nested
deeper than
:data:`MAX_ECHO_DEPTH` is left out too, and what a JSON answer cannot carry
(``NaN``, ``Infinity``, a lone surrogate) is repeated as text. Request models with lists
declare ``FailFast``, so each reports its first invalid item only.
"""

from __future__ import annotations

import base64
import binascii
import json
import math
import re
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
_KEY_FIELD: Final[str] = "[omitted: what was given for a key is not repeated]"
# Request fields that take a key; ``d`` is the private part of a JWK sent as a body.
_KEY_FIELDS: Final[frozenset[str]] = frozenset(
    {"d", "key_pem", "private_key", "public_key", "root_public_key", "signing_key", "trusted_key"}
)
_JWK_D: Final = re.compile(r'\\?"d\\?"\s*:')
_ENCODED: Final = re.compile(r"[A-Za-z0-9+/_-]+={0,2}")
_OPENSSH: Final[str] = "b3BlbnNzaC1rZXktdjE"  # base64 of "openssh-key-v1"
_OPENSSH_HEX: Final[str] = b"openssh-key-v1".hex()
# A key field named inside text: a whole body sent without its JSON content type.
_KEY_FIELD_IN_TEXT: Final = re.compile(
    r'\\?"(?:%s)\\?"\s*:' % "|".join(sorted(_KEY_FIELDS - {"d"}))
)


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


def _private_der(data: bytes) -> bool:
    """Whether *data* starts as a DER private key: a sequence led by version 0 or 1.

    A public key starts with a sequence instead, and a digest does not parse at all.
    """
    if len(data) < 40 or data[0] != 0x30:
        return False
    start = 2 if data[1] < 0x80 else 2 + (data[1] & 0x7F)
    return data[start : start + 3] in (b"\x02\x01\x00", b"\x02\x01\x01")


def _private_text(text: str) -> bool:
    if "PRIVATE KEY-----" in text:
        return True
    if '"kty' in text.replace("\\", "") and _JWK_D.search(text):
        return True
    compact = "".join(text.split())
    if not _ENCODED.fullmatch(compact):
        return False
    if compact.startswith(_OPENSSH) or compact.lower().startswith(_OPENSSH_HEX):
        return True
    for decode in (bytes.fromhex, _from_base64):
        try:
            if _private_der(decode(compact)):
                return True
        except (ValueError, binascii.Error):
            continue
    return False


def _from_base64(text: str) -> bytes:
    plain = text.rstrip("=").replace("-", "+").replace("_", "/")
    return base64.b64decode(plain + "=" * (-len(plain) % 4), validate=True)


def _withheld(value: Any) -> str | None:
    """What to say instead of *value* (already within the echo limit), if it must not return."""
    pending = [value]
    while pending:
        node = pending.pop()
        if isinstance(node, bytes):
            node = node.decode("utf-8", "replace")
        if isinstance(node, str):
            if _private_text(node):
                return _SECRET
            if _KEY_FIELD_IN_TEXT.search(node):
                return _KEY_FIELD
        elif isinstance(node, dict):
            if "kty" in node and "d" in node:
                return _SECRET
            if _KEY_FIELDS.intersection(node):
                return _KEY_FIELD  # a whole body, repeated because another field is missing
            pending.extend(node.keys())
            pending.extend(node.values())
        elif isinstance(node, (list, tuple)):
            pending.extend(node)
    return None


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
    at_key = any(part in _KEY_FIELDS for part in out.get("loc", ()))
    if "input" in out and _fits(out["input"]):
        said = _withheld(out["input"]) or (_KEY_FIELD if at_key else None)
        if said is not None:
            out["input"] = said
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
