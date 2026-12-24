"""Whether an HTTP request asks a model for something, judged by its path or JSON body.

Shared by capture (a model call no hook records is counted as missing,
:mod:`novafabric.capture.hooks._unlisted_host`) and by mocked replay (one the capsule
holds no answer for is refused, :mod:`novafabric.replay._unrecorded_model_call`). It lives
here because the capture hooks run in the user's process, which must not import the
replay engine. Pure functions; no import-time IO.
"""

from __future__ import annotations

import json
import posixpath
from typing import Any
from urllib.parse import unquote, urlsplit

__all__ = [
    "MAX_JUDGED_BODY",
    "MODEL_API_PATHS",
    "asks_a_model",
    "is_model_request_body",
    "model_api_path",
    "model_request_in",
]

#: The largest body parsed to see whether it is a model request. A larger one is not
#: recognised by its body, so a workload's big upload costs replay no parse.
MAX_JUDGED_BODY = 16 * 1024 * 1024

#: A request path ending in one of these asks a model for something, on any host.
MODEL_API_PATHS = (
    "/chat/completions", "/completions", "/responses", "/embeddings", "/messages",
    ":generateContent", ":streamGenerateContent",
    "/api/chat", "/api/generate",  # Ollama
    "/v2/chat",  # Cohere
)

#: AWS Bedrock runtime ``Converse`` / ``InvokeModel``, streamed too. An action alone is
#: far too common (``/invoke``), so it counts only after ``/model/<modelId>``.
_BEDROCK_ACTIONS = frozenset({
    "converse", "converse-stream", "invoke", "invoke-with-response-stream",
    "invoke-with-bidirectional-stream",
})
_BEDROCK_ARN = "/model/arn:"


def _bedrock_action(path: str) -> str | None:
    """The Bedrock runtime action *path* ends in, after ``/model/<modelId>``.

    A model id is one segment, except an ARN, whose ``/`` arrives percent-encoded and is
    decoded by now. Plain searches, not a regular expression: one that tries every
    ``/model/arn:`` as the start of the id takes time quadratic in a path the workload may
    have been given by someone else.
    """
    before, _, action = path.rpartition("/")
    action = action.removesuffix("\n")  # an encoded line end after the action
    if action not in _BEDROCK_ACTIONS:
        return None
    parent, _, model_id = before.rpartition("/")
    if model_id and parent.endswith("/model"):
        return action
    arn = before.find(_BEDROCK_ARN)
    return action if 0 <= arn < len(before) - len(_BEDROCK_ARN) else None


def is_model_request_body(body: Any) -> bool:
    """*body* (bytes or text, already in memory) is a JSON object that names a model and
    holds what to ask it, in the shape a model API takes. ``model`` alone is far too
    common (a device, a car, a database table), and so is ``model`` with a ``message``:
    each input is held to its type, and Cohere v1's ``message`` to a field beside it."""
    return model_request_in(body) is not None


def model_request_in(body: Any) -> dict[str, Any] | None:
    """The parsed *body* when :func:`is_model_request_body`, else ``None``."""
    if isinstance(body, memoryview):
        body = bytes(body)
    if not isinstance(body, (bytes, bytearray, str)) or len(body) > MAX_JUDGED_BODY:
        return None
    try:
        asked = json.loads(body)
    except (ValueError, RecursionError):
        return None
    return asked if asks_a_model(asked) else None


def asks_a_model(asked: Any) -> bool:
    """:func:`is_model_request_body` of a body already parsed."""
    if not isinstance(asked, dict):
        return False
    if _is_name(asked.get("modelId")) and isinstance(asked.get("modelInput"), dict):
        return True  # Bedrock async invoke
    if not _is_name(asked.get("model")):
        return False
    given = asked.get("input")
    if isinstance(given, dict):  # DashScope nests the chat under ``input``
        given = given.get("messages", given.get("prompt"))
    text_or_list = (asked.get("prompt"), asked.get("inputs"), given)
    return (
        any(isinstance(asked.get(name), list) for name in ("messages", "contents", "texts"))
        or any(isinstance(value, (str, list)) for value in text_or_list)
        or (isinstance(asked.get("query"), str) and isinstance(asked.get("documents"), list))
        or (
            isinstance(asked.get("message"), str)
            and (
                isinstance(asked.get("stream"), bool)
                or isinstance(asked.get("chat_history"), list)
                or isinstance(asked.get("preamble"), str)
            )
        )
    )


def _is_name(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def model_api_path(url: Any) -> str | None:
    """The :data:`MODEL_API_PATHS` entry the path of *url* ends in, or the Bedrock runtime
    route it ends in, or ``None``. Case, percent-encoding, dot segments, a ``;`` parameter,
    a trailing slash and a URL ``urlsplit`` refuses do not hide one.
    Only the route is returned, never the request's own text: a path can hold a token."""
    if not isinstance(url, str):
        return None
    try:
        path = urlsplit(url).path
    except ValueError:
        path = url.split("?", 1)[0].split("#", 1)[0]
    # Decoded first, then "." and ".." resolved: what a server that normalises routes.
    segments = (segment.split(";", 1)[0] for segment in unquote(path).split("/"))
    path = posixpath.normpath("/".join(segments)).lower()
    for known in MODEL_API_PATHS:
        if path.endswith(known.lower()):
            return known
    action = _bedrock_action(path)
    return f"/model/{{modelId}}/{action}" if action else None
