"""An Ollama ``/api/generate`` call records its system prompt once (#721).

A ``system`` + ``prompt`` request must capture as ``[system, user]``. Captures made
before the fix hold ``[system, system, user]``; the request comparison must still
accept them for the same request, and still refuse a changed system prompt.
"""

from __future__ import annotations

from typing import Any

from novafabric.capture.hooks._ollama import OLLAMA_GENERATE_SURFACE, request_body
from novafabric.capture.hooks._otel_genai import extract_request_attributes
from novafabric.replay._request_compare import compare_request

_URL = "http://127.0.0.1:11434/api/generate"
_REQUEST: dict[str, Any] = {
    "model": "llama3",
    "system": "You are terse.",
    "prompt": "Name a prime.",
    "stream": False,
}


def _captured(body: dict[str, Any]) -> list[Any]:
    rb = request_body(body, OLLAMA_GENERATE_SURFACE)
    attrs = extract_request_attributes(
        rb, url=_URL, gen_ai_system="ollama", operation_name="text_completion"
    )
    return list(attrs["gen_ai.request.messages"])


def test_a_generate_call_with_a_system_prompt_records_it_once() -> None:
    assert _captured(_REQUEST) == [
        {"role": "system", "content": "You are terse."},
        {"role": "user", "content": "Name a prime."},
    ]


def test_a_capture_made_before_the_fix_still_matches_the_same_request() -> None:
    old_record = {
        "gen_ai.request.model": "llama3",
        "gen_ai.request.messages": [
            {"role": "system", "content": "You are terse."},
            {"role": "system", "content": "You are terse."},
            {"role": "user", "content": "Name a prime."},
        ],
    }
    assert compare_request(old_record, _REQUEST, OLLAMA_GENERATE_SURFACE) == []


def test_a_changed_system_prompt_still_differs_from_an_old_capture() -> None:
    old_record = {
        "gen_ai.request.model": "llama3",
        "gen_ai.request.messages": [
            {"role": "system", "content": "You are terse."},
            {"role": "system", "content": "You are terse."},
            {"role": "user", "content": "Name a prime."},
        ],
    }
    changed = {**_REQUEST, "system": "You are verbose."}
    assert compare_request(old_record, changed, OLLAMA_GENERATE_SURFACE) == ["messages"]
