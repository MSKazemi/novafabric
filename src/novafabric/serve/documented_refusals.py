"""The ``responses=`` entries for the 4xx answers of a dashboard route. Documentation only.

FastAPI documents only its own 422, whose ``detail`` is a list. A route that refuses a request
itself, and the checks around every route, answer ``{"detail": "<text>"}``.
"""

from __future__ import annotations

from typing import Any, Final


def _object(**properties: dict[str, Any]) -> dict[str, Any]:
    return {"type": "object", "properties": properties, "required": list(properties)}


_TEXT: Final = _object(detail={"type": "string"})
_FRAMEWORK_422: Final = {"$ref": "#/components/schemas/HTTPValidationError"}
_WRONG_HOST: Final = _object(
    error={"type": "string", "const": "host_not_localhost"},
    host={"anyOf": [{"type": "string"}, {"type": "null"}]},
)

_REFUSALS: Final[dict[int, tuple[str, dict[str, Any]]]] = {
    400: ("The request body cannot be decoded, or its content is refused.", _TEXT),
    401: ("The bearer token is missing or not valid.", _TEXT),
    403: (
        "The credential lacks the scope, the request names a path that the server does not "
        "open, or the `Host` header is not an allowed name.",
        {"anyOf": [_TEXT, _WRONG_HOST]},
    ),
    409: ("The request would write into a sealed capsule.", _TEXT),
    413: ("The request body is over the size limit.", _TEXT),
    422: (
        "The request does not match its schema (`detail` is a list), or its content or a stored "
        "record that the route reads cannot be used (`detail` is a text).",
        {"anyOf": [_FRAMEWORK_422, _TEXT]},
    ),
    429: ("Too many refused sign-ins; `Retry-After` says when to try again.", _TEXT),
}


def documented_refusals(*codes: int) -> dict[int | str, dict[str, Any]]:
    """The entries for *codes*. Name 422 only on a route that answers it with a text."""
    return {
        code: {
            "description": _REFUSALS[code][0],
            "content": {"application/json": {"schema": _REFUSALS[code][1]}},
        }
        for code in codes
    }
