"""Deterministic synthetic chat-completion payloads (experimental).

Not a language model: the answer is a fixed sentence plus a digest of the request, so the same
request always gets the same answer. Pure standard library, so the Ray Serve deployment in
``server.py`` and the tests share one definition.

The ``model`` field of a request selects the behaviour: ``synthetic-ok``, ``synthetic-error``
(HTTP 500) or ``synthetic-slow`` (the answer is delayed past the demo client's timeout).
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from typing import Any

MODEL_OK = "synthetic-ok"
MODEL_ERROR = "synthetic-error"
MODEL_SLOW = "synthetic-slow"
#: Only for ``demo.py``: the replica that gets it exits without an answer.
MODEL_CRASH = "synthetic-crash"
SLOW_SECONDS = 2.0
#: Pause between stream chunks, so a client can close a stream while it is still open.
CHUNK_SECONDS = 0.05


def _answer(payload: dict[str, Any]) -> str:
    encoded = json.dumps(payload.get("messages", []), sort_keys=True).encode()
    return f"synthetic answer {hashlib.sha256(encoded).hexdigest()[:12]} (no model was run)"


def completion(payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    """``(status code, JSON body)`` for a non-streaming request."""
    model = str(payload.get("model", ""))
    if model == MODEL_ERROR:
        return 500, {"error": {"type": "synthetic_error", "message": "requested failure"}}
    if model not in (MODEL_OK, MODEL_SLOW):
        return 404, {"error": {"type": "model_not_found", "message": "unknown synthetic model"}}
    return 200, {
        "id": "chatcmpl-synthetic",
        "object": "chat.completion",
        "model": model,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": _answer(payload)},
                "finish_reason": "stop",
            }
        ],
    }


def sse_chunks(payload: dict[str, Any]) -> Iterator[bytes]:
    """The server-sent events of a streaming request, ending with ``[DONE]``."""
    for index, word in enumerate(_answer(payload).split(" ")):
        chunk = {
            "id": "chatcmpl-synthetic",
            "object": "chat.completion.chunk",
            "model": str(payload.get("model", "")),
            "choices": [
                {"index": 0, "delta": {"content": word if index == 0 else f" {word}"}}
            ],
        }
        yield f"data: {json.dumps(chunk)}\n\n".encode()
    yield b"data: [DONE]\n\n"
